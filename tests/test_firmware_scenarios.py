import pytest
from pydantic import ValidationError

from tracecad.firmware.adapter import lab_script
from tracecad.firmware.checking import relevant
from tracecad.firmware.models import LONGEST_NS, Scenario, evaluate, validate_scenario
from tracecad.firmware.qualification import digest


def scenario(**changes):
    return Scenario.model_validate({"id": "functional", "end_ns": 100, **changes})


def test_existing_scenario_digests():
    diagnostic = Scenario.model_validate({
        "id": "functional", "observe_from_ns": 1_000_000_000, "end_ns": 15_000_000_000,
        "inputs": [{"at_ns": 5_000_000_000, "gpio": 27, "level": 1}],
        "feedback": [{"output": 25, "input": 32, "delay_ns": 200_000_000, "inverted": False}],
        "pulls": {"27": 0, "32": 0},
        "checks": [{"kind": "pulse", "gpio": 25, "level": 1,
                    "min_ns": 200_000_000, "max_ns": 230_000_000}],
    })
    quiet_level = scenario(checks=[{"kind": "quiet", "gpio": 1}, {"kind": "level", "gpio": 2, "level": 0}])
    for model, expected in (
        (diagnostic, "4d229647b1b192047a08cbd1ef0dca6400f5887f628a396f09001d997bc64439"),
        (quiet_level, "431662c24f6f1dff3faf47f57ad2e64c6295eadb0cbc9dc04738d35b990f641d"),
        (scenario(), "f5230df09affad033cbf95d5b8253cdd17abc45f31b55ada7f44eb1b34a2cf5b"),
    ):
        assert digest(model.model_dump(mode="json", exclude_none=True)) == expected


def test_plain_json_dump_preserves_old_scenario_and_serial_roundtrip():
    assert "analog" not in scenario().model_dump(mode="json")
    serial = scenario(checks=[{"kind": "serial", "excludes": "ERROR"}])
    assert Scenario.model_validate(serial.model_dump(mode="json")) == serial


def test_strict_bounds_and_extra_fields():
    for changes in (
        {"end_ns": LONGEST_NS + 1},
        {"end_ns": True},
        {"inputs": [{"at_ns": 100, "gpio": 1, "level": 1}]},
        {"inputs": [{"at_ns": 0, "gpio": 1, "level": 1}] * 129},
        {"feedback": [{"output": 1, "input": 2, "delay_ns": 1, "inverted": False}] * 17},
        {"unexpected": 1},
    ):
        with pytest.raises(ValidationError):
            scenario(**changes)


def test_validate_requires_bound_pins_and_no_competing_drivers():
    mcu = {"pins": {"1": "A", "2": "B", "3": "B"}}
    validate_scenario(scenario(inputs=[{"at_ns": 0, "gpio": 1, "level": 1}]), mcu)
    with pytest.raises(ValueError):
        validate_scenario(scenario(checks=[{"kind": "level", "gpio": 4}]), mcu)
    with pytest.raises(ValueError):
        validate_scenario(
            scenario(
                inputs=[{"at_ns": 0, "gpio": 2, "level": 1}],
                feedback=[{"output": 1, "input": 3, "delay_ns": 1, "inverted": False}],
            ),
            mcu,
        )


def test_rejects_simultaneous_conflicting_inputs():
    conflicting = scenario(inputs=[
        {"at_ns": 0, "gpio": 1, "level": 0},
        {"at_ns": 0, "gpio": 1, "level": 1},
    ])
    with pytest.raises(ValueError):
        validate_scenario(conflicting, {"pins": {"1": "A"}})


def test_checks_cannot_assert_on_external_driver_net():
    test_scenario = scenario(
        inputs=[{"at_ns": 0, "gpio": 1, "level": 1}],
        checks=[{"kind": "level", "gpio": 2}],
    )
    with pytest.raises(ValueError):
        validate_scenario(test_scenario, {"pins": {"1": "A", "2": "A"}})


def test_feedback_requires_output_capable_gpio():
    test_scenario = scenario(feedback=[
        {"output": 34, "input": 1, "delay_ns": 0, "inverted": False},
    ])
    with pytest.raises(ValueError):
        validate_scenario(test_scenario, {"pins": {"34": "A", "1": "B"}})


def test_empty_and_unmodeled_observations_are_unknown():
    check = {"kind": "quiet", "gpio": 1}
    assert evaluate(scenario(checks=[check]), [])["status"] == "unknown"
    assert evaluate(scenario(checks=[check]), [{"at_ns": 0, "kind": "unknown"}])["status"] == "unknown"
    assert evaluate(scenario(), [])["status"] == "unknown"


def test_failure_dominates_missing_observations():
    checks = [{"kind": "level", "gpio": 1}, {"kind": "level", "gpio": 2}]
    result = evaluate(scenario(checks=checks), [{"at_ns": 99, "kind": "gpio", "gpio": 1, "level": 0}])
    assert result["status"] == "fail"
    assert [check["status"] for check in result["checks"]] == ["fail", "unknown"]


def test_pulse_width_and_quiet_observations():
    pulse = {"kind": "pulse", "gpio": 1, "min_ns": 10, "max_ns": 20}
    events = [
        {"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 0},
        {"at_ns": 10, "kind": "gpio", "gpio": 1, "level": 1},
        {"at_ns": 25, "kind": "gpio", "gpio": 1, "level": 0},
        {"at_ns": 99, "kind": "gpio", "gpio": 2, "level": 0},
    ]
    assert evaluate(scenario(checks=[pulse]), events)["status"] == "pass"
    assert evaluate(scenario(checks=[{**pulse, "max_ns": 14}]), events)["status"] == "fail"
    assert evaluate(scenario(checks=[{"kind": "quiet", "gpio": 1}]), events)["status"] == "fail"


def test_open_pulse_after_valid_pulse_does_not_pass():
    pulse = {"kind": "pulse", "gpio": 1, "min_ns": 1, "max_ns": 20}
    events = [
        {"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 0},
        {"at_ns": 10, "kind": "gpio", "gpio": 1, "level": 1},
        {"at_ns": 20, "kind": "gpio", "gpio": 1, "level": 0},
        {"at_ns": 99, "kind": "gpio", "gpio": 1, "level": 1},
    ]
    assert evaluate(scenario(checks=[pulse]), events)["status"] == "unknown"


def test_level_uses_last_output_and_not_input_or_feedback():
    check = scenario(checks=[{"kind": "level", "gpio": 1}])
    assert evaluate(check, [{"at_ns": 1, "kind": "gpio", "gpio": 1, "level": 1}])["status"] == "pass"
    for kind in ("input", "feedback"):
        assert evaluate(check, [{"at_ns": 1, "kind": kind, "gpio": 1, "level": 1}])["status"] == "unknown"
    events = [
        {"at_ns": 1, "kind": "gpio", "gpio": 1, "level": 1},
        {"at_ns": 2, "kind": "gpio", "gpio": 1, "level": "Z"},
    ]
    assert evaluate(check, events)["status"] == "unknown"


def test_quiet_uses_initial_output_without_end_event():
    check = scenario(checks=[{"kind": "quiet", "gpio": 1}])
    events = [
        {"at_ns": 0, "kind": "reset"},
        {"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 0},
        {"at_ns": 1, "kind": "input", "gpio": 2, "level": "Z"},
    ]
    assert evaluate(check, events)["status"] == "pass"


def test_pulse_absent_or_stuck_longer_than_max_fails():
    check = scenario(checks=[{"kind": "pulse", "gpio": 1, "max_ns": 20}])
    inactive = [{"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 0}]
    assert evaluate(check, inactive)["status"] == "fail"
    assert evaluate(check, [*inactive, {"at_ns": 10, "kind": "gpio", "gpio": 1, "level": 1}])["status"] == "fail"


def test_floating_state_does_not_create_pulse_edges():
    check = scenario(checks=[{"kind": "pulse", "gpio": 1, "max_ns": 20}])
    events = [
        {"at_ns": 0, "kind": "gpio", "gpio": 1, "level": "Z"},
        {"at_ns": 1, "kind": "gpio", "gpio": 1, "level": 0},
        {"at_ns": 2, "kind": "gpio", "gpio": 1, "level": 1},
        {"at_ns": 10, "kind": "gpio", "gpio": 1, "level": 0},
    ]
    assert evaluate(check, events)["status"] == "pass"
    events[2]["level"] = "X"
    assert evaluate(check, events)["status"] == "unknown"


def test_pulse_active_at_start_has_unknown_rising_edge():
    check = scenario(checks=[{"kind": "pulse", "gpio": 1, "min_ns": 20, "max_ns": 90}])
    events = [
        {"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 1},
        {"at_ns": 10, "kind": "gpio", "gpio": 1, "level": 0},
    ]
    assert evaluate(check, events)["status"] == "unknown"


def test_pulse_timeout_remains_failure_if_pin_later_becomes_unknown():
    check = scenario(checks=[{"kind": "pulse", "gpio": 1, "max_ns": 20}])
    events = [
        {"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 0},
        {"at_ns": 1, "kind": "gpio", "gpio": 1, "level": 1},
        {"at_ns": 30, "kind": "gpio", "gpio": 1, "level": "X"},
    ]
    assert evaluate(check, events)["status"] == "fail"


def test_undriven_feedback_source_blocks_serial_even_with_input_pull():
    case = scenario(observe_from_ns=50, pulls={"2": 0},
                    feedback=[{"output": 1, "input": 2, "delay_ns": 0, "inverted": False}],
                    checks=[{"kind": "serial", "contains": "ok"}])
    events = [{"kind": "gpio", "gpio": 1, "level": "Z", "at_ns": 10},
              {"kind": "unknown", "gpio": 1, "at_ns": 10, "reason": "undriven_pull", "pull": "U"}]
    result = evaluate(case, events, serial=b"ok")
    assert result["status"] == "unknown"
    assert "GPIO 1" in result["checks"][0]["detail"] and "10 ns" in result["checks"][0]["detail"]
    assert evaluate(case, relevant(case, iter(events)), serial=b"ok") == result


@pytest.mark.parametrize(("drive", "expected"), [(40, "pass"), (50, "unknown"), (60, "unknown")])
def test_undriven_interval_at_observation_boundary(drive, expected):
    case = scenario(observe_from_ns=50, checks=[{"kind": "quiet", "gpio": 1}])
    events = [{"kind": "gpio", "gpio": 1, "level": "Z", "at_ns": 10},
              {"kind": "unknown", "gpio": 1, "at_ns": 10, "reason": "undriven_pull", "pull": "U"},
              {"kind": "gpio", "gpio": 1, "level": 1, "at_ns": drive}]
    check = evaluate(case, events)["checks"][0]
    assert check["status"] == expected
    assert "GPIO 1" in check["detail"] and "10" in check["detail"] and str(drive) in check["detail"]
    if drive < 50:
        assert "before" in check["detail"]


@pytest.mark.parametrize("later", [False, True])
def test_repeated_undriven_observations_end_only_at_known_drive(later):
    case = scenario(observe_from_ns=50, checks=[{"kind": "quiet", "gpio": 1}])
    events = [
        {"kind": "gpio", "gpio": 1, "level": "Z", "at_ns": 10},
        {"kind": "unknown", "gpio": 1, "at_ns": 10, "reason": "undriven_pull", "pull": "U"},
        {"kind": "gpio", "gpio": 1, "level": "Z", "at_ns": 20},
        {"kind": "unknown", "gpio": 1, "at_ns": 20, "reason": "undriven_pull", "pull": "U"},
        {"kind": "gpio", "gpio": 1, "level": 1, "at_ns": 40},
    ]
    if later:
        events.extend([
            {"kind": "gpio", "gpio": 1, "level": "Z", "at_ns": 60},
            {"kind": "unknown", "gpio": 1, "at_ns": 60, "reason": "undriven_pull", "pull": "U"},
            {"kind": "gpio", "gpio": 1, "level": 1, "at_ns": 70},
        ])
    result = evaluate(case, events)
    detail = result["checks"][0]["detail"]
    assert result["status"] == ("unknown" if later else "pass")
    begin, end = (60, 70) if later else (10, 40)
    assert f"{begin} ns" in detail and f"{end} ns" in detail
    assert "20 ns" not in detail
    assert evaluate(case, relevant(case, iter(events))) == result


def test_undriven_interval_preserves_failure_and_scoped_level_rule():
    case = scenario(checks=[{"kind": "level", "gpio": 1, "level": 1}])
    events = [{"kind": "gpio", "gpio": 1, "level": "Z", "at_ns": 10},
              {"kind": "unknown", "gpio": 1, "at_ns": 10, "reason": "undriven_pull", "pull": "D"},
              {"kind": "gpio", "gpio": 1, "level": 0, "at_ns": 20}]
    check = evaluate(case, events)["checks"][0]
    assert check["status"] == "fail"
    assert "observed final level" in check["detail"] and "10" in check["detail"] and "20" in check["detail"]
    events[-1]["level"] = 1
    assert evaluate(case, events)["status"] == "unknown"


def test_undriven_open_interval_and_tied_repetition_keep_order():
    case = scenario(observe_from_ns=50, checks=[{"kind": "pulse", "gpio": 1, "max_ns": 30}])
    events = [
        {"kind": "gpio", "gpio": 1, "level": "Z", "at_ns": 10},
        {"kind": "unknown", "gpio": 1, "at_ns": 10, "reason": "undriven_pull", "pull": "U"},
        {"kind": "gpio", "gpio": 1, "level": 0, "at_ns": 50},
        {"kind": "gpio", "gpio": 1, "level": 1, "at_ns": 60},
        {"kind": "gpio", "gpio": 1, "level": 0, "at_ns": 70},
        {"kind": "gpio", "gpio": 1, "level": "Z", "at_ns": 80},
        {"kind": "unknown", "gpio": 1, "at_ns": 80, "reason": "undriven_pull", "pull": "D"},
    ]
    result = evaluate(case, events)
    assert result["status"] == "unknown"
    assert "10 ns" in result["checks"][0]["detail"]
    assert "50 ns" in result["checks"][0]["detail"]
    assert evaluate(case, relevant(case, iter(events))) == result
    open_case = scenario(checks=[{"kind": "quiet", "gpio": 1}])
    detail = evaluate(open_case, events[-2:])["checks"][0]["detail"]
    assert "80 ns" in detail and "100 ns" in detail


@pytest.mark.parametrize("intermediate", [
    pytest.param({"kind": "gpio", "gpio": 1, "level": "Z", "at_ns": 30}, id="Z N"),
    {"kind": "reset", "at_ns": 30},
])
def test_undriven_state_survives_non_drive_before_boundary(intermediate):
    case = scenario(observe_from_ns=50, checks=[{"kind": "pulse", "gpio": 1, "max_ns": 30}])
    events = [
        {"kind": "gpio", "gpio": 1, "level": "Z", "at_ns": 10},
        {"kind": "unknown", "gpio": 1, "at_ns": 10, "reason": "undriven_pull", "pull": "U"},
        intermediate,
        {"kind": "gpio", "gpio": 1, "level": 0, "at_ns": 50},
        {"kind": "gpio", "gpio": 1, "level": 1, "at_ns": 60},
        {"kind": "gpio", "gpio": 1, "level": 0, "at_ns": 70},
    ]
    result = evaluate(case, events)
    assert result["status"] == "unknown"
    detail = result["checks"][0]["detail"]
    assert "uncertainty" in detail and "10 ns" in detail and "50 ns" in detail


def test_tied_pull_after_drive_and_carried_level_follow_existing_rules():
    case = scenario(observe_from_ns=50, checks=[{"kind": "level", "gpio": 1}])
    pull = {"kind": "unknown", "gpio": 1, "at_ns": 50, "reason": "undriven_pull", "pull": "U"}
    drive = {"kind": "gpio", "gpio": 1, "level": 1, "at_ns": 50}
    assert evaluate(case, [drive, pull])["status"] == "unknown"
    assert evaluate(case, [{**pull, "at_ns": 10}, drive])["status"] == "pass"


def test_explicit_observation_window_matches_diagnostic_pulse():
    events = [
        {"at_ns": 0, "kind": "gpio", "gpio": 25, "level": "X"},
        {"at_ns": 363_429_296, "kind": "reset", "detail": "SW_CPU_RESET"},
        {"at_ns": 701_635_592, "kind": "gpio", "gpio": 25, "level": "X"},
        {"at_ns": 701_637_816, "kind": "gpio", "gpio": 25, "level": 0},
        {"at_ns": 5_000_507_659, "kind": "gpio", "gpio": 25, "level": 1},
        {"at_ns": 5_201_510_557, "kind": "gpio", "gpio": 25, "level": 0},
    ]
    data = {"id": "pulse", "end_ns": 6_000_000_000, "checks": [
        {"kind": "pulse", "gpio": 25, "min_ns": 200_000_000, "max_ns": 210_000_000},
    ]}
    assert evaluate(Scenario.model_validate(data), events)["status"] == "unknown"
    window = Scenario.model_validate({**data, "observe_from_ns": 1_000_000_000})
    assert evaluate(window, events)["status"] == "pass"
    assert events[0]["at_ns"] == 0
    assert window.model_dump(mode="json")["observe_from_ns"] == 1_000_000_000


@pytest.mark.parametrize("start", [-1, 100, 101, True, 1.5])
def test_observation_window_is_strictly_bounded(start):
    with pytest.raises(ValidationError):
        scenario(observe_from_ns=start)


def test_window_carries_pin_state_without_inventing_an_edge():
    window = scenario(observe_from_ns=50, checks=[{"kind": "pulse", "gpio": 1, "max_ns": 60}])
    events = [
        {"at_ns": 10, "kind": "gpio", "gpio": 1, "level": 1},
        {"at_ns": 70, "kind": "gpio", "gpio": 1, "level": 0},
    ]
    assert evaluate(window, events)["status"] == "unknown"
    assert evaluate(scenario(observe_from_ns=50, checks=[{"kind": "quiet", "gpio": 1}]),
                    events[:1])["status"] == "pass"
    assert evaluate(scenario(observe_from_ns=50, checks=[{"kind": "pulse", "gpio": 1, "max_ns": 20}]),
                    events[:1])["status"] == "fail"


def test_window_retains_unresolved_limitations_and_later_resets():
    window = scenario(observe_from_ns=50, checks=[{"kind": "level", "gpio": 1}])
    high = {"at_ns": 10, "kind": "gpio", "gpio": 1, "level": 1}
    limitation = {"at_ns": 20, "kind": "unknown", "detail": "unmodeled peripheral write"}
    assert evaluate(window, [high, limitation])["status"] == "unknown"
    assert evaluate(window, [high, {"at_ns": 60, "kind": "reset"}])["status"] == "unknown"
    assert evaluate(window, [high, {"at_ns": 30, "kind": "reset"}])["status"] == "unknown"
    assert evaluate(window, [high, {"at_ns": 30, "kind": "gpio", "gpio": 1, "level": "X"}])["status"] == "unknown"


def test_later_reset_breaks_pulse_and_final_state_continuity():
    events = [
        {"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 0},
        {"at_ns": 60, "kind": "gpio", "gpio": 1, "level": 1},
        {"at_ns": 65, "kind": "reset"},
        {"at_ns": 90, "kind": "gpio", "gpio": 1, "level": 0},
    ]
    pulse = scenario(observe_from_ns=50, checks=[{"kind": "pulse", "gpio": 1, "max_ns": 20}])
    assert evaluate(pulse, events)["status"] == "unknown"
    level = scenario(observe_from_ns=50, checks=[{"kind": "level", "gpio": 1}])
    assert evaluate(level, events[:3])["status"] == "unknown"


def test_uncertain_feedback_in_or_carried_into_window_blocks_pass():
    check = scenario(observe_from_ns=50, checks=[{"kind": "level", "gpio": 1}])
    output = {"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 1}
    feedback = {"at_ns": 20, "kind": "feedback", "gpio": 2, "level": "X"}
    resolved = {"at_ns": 70, "kind": "feedback", "gpio": 2, "level": 0}
    assert evaluate(check, [output, feedback, resolved])["status"] == "unknown"
    assert evaluate(check, [output, {**feedback, "at_ns": 60, "level": "Z"}])["status"] == "unknown"
    assert evaluate(check, [output, feedback, {**resolved, "at_ns": 40}])["status"] == "pass"


def test_unknown_event_breaks_pulse_continuity_but_retains_prior_failure():
    check = scenario(observe_from_ns=50, checks=[{"kind": "pulse", "gpio": 1, "max_ns": 20}])
    events = [
        {"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 0},
        {"at_ns": 60, "kind": "gpio", "gpio": 1, "level": 1},
        {"at_ns": 65, "kind": "unknown", "gpio": 1},
        {"at_ns": 90, "kind": "gpio", "gpio": 1, "level": 0},
    ]
    assert evaluate(check, events)["status"] == "unknown"
    events[2]["at_ns"] = 85
    events[3]["at_ns"] = 95
    assert evaluate(check, events)["status"] == "fail"


def test_window_does_not_change_prior_evaluation_or_raw_events():
    checks = [{"kind": "quiet", "gpio": 1}]
    events = [
        {"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 0},
        {"at_ns": 10, "kind": "gpio", "gpio": 1, "level": 1},
    ]
    full = scenario(checks=checks)
    narrowed = scenario(observe_from_ns=50, checks=checks)
    prior_result = evaluate(full, events)
    assert prior_result["status"] == "fail"
    assert evaluate(narrowed, events)["status"] == "pass"
    assert prior_result["status"] == "fail"
    assert full.model_dump(mode="json") != narrowed.model_dump(mode="json")
    assert events == [
        {"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 0},
        {"at_ns": 10, "kind": "gpio", "gpio": 1, "level": 1},
    ]


def test_feedback_is_unresolved_until_initial_application_or_pull():
    feedback = [{"output": 1, "input": 2, "delay_ns": 100, "inverted": False}]
    check = {"kind": "level", "gpio": 1}
    events = [{"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 1}]
    no_pull = scenario(feedback=feedback, checks=[check])
    assert evaluate(no_pull, events)["status"] == "unknown"
    assert evaluate(scenario(feedback=feedback, pulls={"2": 0}, checks=[check]), events)["status"] == "pass"
    assert evaluate(no_pull, [*events, {"at_ns": 10, "kind": "feedback", "gpio": 2, "level": 0}])["status"] == "unknown"
    with_pull = scenario(feedback=feedback, pulls={"2": 0}, checks=[check])
    assert evaluate(with_pull, [*events, {"at_ns": 10, "kind": "feedback", "gpio": 2, "level": 0}])["status"] == "pass"


def test_feedback_application_at_or_before_window_start_resolves_initial_state():
    check = scenario(
        observe_from_ns=50,
        feedback=[{"output": 1, "input": 2, "delay_ns": 10, "inverted": False}],
        checks=[{"kind": "level", "gpio": 1}],
    )
    output = {"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 1}
    for at_ns in (10, 50):
        feedback = {"at_ns": at_ns, "kind": "feedback", "gpio": 2, "level": 0}
        assert evaluate(check, [output, feedback])["status"] == "pass"
    floating = {"at_ns": 10, "kind": "feedback", "gpio": 2, "level": "Z"}
    boundary = {"at_ns": 50, "kind": "feedback", "gpio": 2, "level": 0}
    assert evaluate(check, [output, floating, boundary])["status"] == "pass"
    feedback = {"at_ns": 51, "kind": "feedback", "gpio": 2, "level": 0}
    assert evaluate(check, [output, feedback])["status"] == "unknown"


def test_inconclusive_feedback_downgrades_only_passes():
    check = scenario(checks=[{"kind": "level", "gpio": 1}])
    high = [{"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 1}]
    low = [{"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 0}]
    assert evaluate(check, high, inconclusive_feedback=True)["status"] == "unknown"
    assert evaluate(check, low, inconclusive_feedback=True)["status"] == "fail"


@pytest.mark.parametrize(("key", "output", "status"), [
    ("contains", b"READY", "pass"), ("contains", b"other", "fail"),
    ("contains", b"", "unknown"), ("contains", b"other REA", "unknown"),
    ("excludes", b"READY", "fail"),
    ("excludes", b"other", "pass"), ("excludes", b"", "unknown"),
    ("excludes", b"other REA", "unknown"),
])
def test_serial_checks(key, output, status):
    check = scenario(observe_from_ns=50, checks=[{"kind": "serial", key: "READY"}])
    row = evaluate(check, [], serial=output)["checks"][0]
    assert row["status"] == status
    assert row["kind"] == "serial" and row[key] == "READY"
    assert '"READY"' in row["detail"]


@pytest.mark.parametrize("event", [
    {"at_ns": 60, "kind": "reset"},
    {"at_ns": 10, "kind": "unknown", "detail": "unmodeled peripheral write"},
])
def test_serial_uncertainty_downgrades_pass_but_not_failure(event):
    check = scenario(observe_from_ns=50, checks=[
        {"kind": "serial", "contains": "READY"},
        {"kind": "serial", "excludes": "READY"},
    ])
    assert [row["status"] for row in evaluate(check, [event], serial=b"READY")["checks"]] == [
        "unknown", "fail",
    ]


@pytest.mark.parametrize("check", [
    {"kind": "serial"},
    {"kind": "serial", "contains": "A", "excludes": "B"},
    {"kind": "serial", "contains": "A", "excludes": None},
    {"kind": "serial", "contains": "A", "gpio": 1},
    {"kind": "pulse", "gpio": 1, "contains": "A"},
    {"kind": "serial", "contains": ""},
    {"kind": "serial", "contains": "A\n"},
    {"kind": "serial", "contains": "é"},
    {"kind": "serial", "contains": "A" * 257},
])
def test_invalid_serial_checks(check):
    with pytest.raises(ValidationError):
        scenario(checks=[check])


def test_serial_only_scenario_needs_no_pins():
    check = scenario(checks=[{"kind": "serial", "contains": "READY"}])
    assert Scenario.model_validate(check.model_dump()) == check
    validate_scenario(check, {"pins": {}})
    assert lab_script(check, {"pins": {}}) == ""


def test_restarted_downgrades_only_serial_passes():
    checks = scenario(checks=[
        {"kind": "serial", "contains": "READY"},
        {"kind": "serial", "excludes": "READY"},
        {"kind": "level", "gpio": 1},
    ])
    events = [{"at_ns": 0, "kind": "gpio", "gpio": 1, "level": 1}]
    rows = evaluate(checks, events, serial=b"READY", restarted=True)["checks"]
    assert [row["status"] for row in rows] == ["unknown", "fail", "pass"]
    assert rows[0]["detail"].endswith("; the firmware restarted during the run")


def test_analog_round_trip_and_script():
    analog = [{"at_ns": 20, "gpio": 34, "mv": 3300}, {"at_ns": 0, "gpio": 32, "mv": 0}]
    model = scenario(analog=analog, inputs=[{"at_ns": 1, "gpio": 4, "level": 1}])
    assert Scenario.model_validate(model.model_dump()) == model
    assert "analog" not in scenario().model_dump()
    assert "analog" not in scenario(analog=None).model_dump_json()
    assert lab_script(model, {"pins": {"32": "A", "34": "B", "4": "C"}}) == (
        "I 1 4 1\nA 0 32 0\nA 20 34 3300\n"
    )


@pytest.mark.parametrize("analog", [
    [], [{"at_ns": 0, "gpio": 32, "mv": 0}] * 129,
    *[[{"at_ns": 0, "gpio": gpio, "mv": 0}] for gpio in (31, 40, True, 1.5)],
    *[[{"at_ns": 0, "gpio": 32, "mv": mv}] for mv in (-1, 3301, True, 1.5)],
    [{"at_ns": 100, "gpio": 32, "mv": 0}],
])
def test_analog_bounds(analog):
    with pytest.raises(ValidationError):
        scenario(analog=analog)


@pytest.mark.parametrize("changes", [
    {"inputs": [{"at_ns": 0, "gpio": 4, "level": 1}]},
    {"pulls": {"4": 0}},
    {"feedback": [{"output": 5, "input": 4, "delay_ns": 1, "inverted": False}]},
    {"feedback": [{"output": 4, "input": 5, "delay_ns": 1, "inverted": False}]},
    {"checks": [{"kind": "level", "gpio": 4}]},
    {"analog": [{"at_ns": 0, "gpio": 32, "mv": 0}, {"at_ns": 1, "gpio": 33, "mv": 1}]},
    {"analog": [{"at_ns": 0, "gpio": 32, "mv": 0}, {"at_ns": 0, "gpio": 32, "mv": 1}]},
])
def test_analog_net_conflicts(changes):
    data = {"analog": [{"at_ns": 0, "gpio": 32, "mv": 0}], **changes}
    with pytest.raises(ValueError):
        validate_scenario(scenario(**data), {"pins": {"32": "A", "33": "A", "4": "A", "5": "B"}})


def test_analog_requires_connected_pin_and_does_not_affect_pulse():
    model = scenario(analog=[{"at_ns": 0, "gpio": 34, "mv": 1000}],
                     checks=[{"kind": "pulse", "gpio": 4}])
    with pytest.raises(ValueError):
        validate_scenario(model, {"pins": {"4": "B"}})
    validate_scenario(model, {"pins": {"34": "A", "4": "B"}})
    events = [{"at_ns": 0, "kind": "gpio", "gpio": 4, "level": 0},
              {"at_ns": 1, "kind": "analog", "pin": 34, "mv": 1000},
              {"at_ns": 2, "kind": "gpio", "gpio": 4, "level": 1},
              {"at_ns": 3, "kind": "gpio", "gpio": 4, "level": 0}]
    assert evaluate(model, events)["status"] == "pass"
