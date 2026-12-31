import pytest
from esp32_fixtures import initial_pads
from firmware_fakes import (
    cleanup_folders,  # noqa: F401 - pytest discovers the autouse fixture
    folder,
)

from tracecad.firmware.adapter import lab_events
from tracecad.firmware.models import Scenario, evaluate
from tracecad.firmware.stream import Stream


def fixture(tmp_path):
    (tmp_path / "tap.txt").write_text(
        "trace-tap 1\n" + initial_pads(g4="L N") + "R 0 f 1 1\nP 10 4 H N gpio p\n"
    )
    (tmp_path / "lab.events").write_text("trace-lab 1\n")
    (tmp_path / "uart.log").write_bytes(b"password=secret\n")
    return Scenario(id="test", end_ns=100)


def test_complete_and_incremental_trace_hides_uart(tmp_path):
    scenario = fixture(tmp_path)
    stream = Stream(folder(tmp_path), scenario, {4})
    first = stream.poll()
    assert first
    assert stream.poll() == []
    result = stream.finish()
    assert any(event.get("level") == 1 and event["at_ns"] == 10 for event in result)
    assert any(event["kind"] == "uart" and "untimed" in event["detail"] for event in result)
    assert "secret" not in repr(result)


@pytest.mark.parametrize("file,content", [
    ("tap.txt", "trace-tap 1\n" + initial_pads(g4="L N")),
    ("lab.events", "trace-lab 1\nI 0 4 Z"),
])
def test_incomplete_stream_fails_closed(tmp_path, file, content):
    scenario = fixture(tmp_path)
    (tmp_path / file).write_text(content)
    with pytest.raises(ValueError):
        Stream(folder(tmp_path), scenario, {4}).finish()


def test_missing_script_input_fails(tmp_path):
    fixture(tmp_path)
    scenario = Scenario.model_validate({
        "id": "test", "end_ns": 100, "inputs": [{"at_ns": 20, "gpio": 4, "level": 1}],
    })
    with pytest.raises(ValueError):
        Stream(folder(tmp_path), scenario, {4}).finish()


def test_feedback_matches_initial_and_delayed_transitions(tmp_path):
    fixture(tmp_path)
    scenario = Scenario.model_validate({
        "id": "test", "end_ns": 100,
        "feedback": [{"output": 4, "input": 5, "delay_ns": 3, "inverted": True}],
    })
    (tmp_path / "tap.txt").write_text(
        "trace-tap 1\n" + initial_pads(g4="L N") + "R 0 f 1 1\nP 10 4 H N gpio p\n"
    )
    (tmp_path / "lab.events").write_text(
        "trace-lab 1\nF 3 4 5 1\nF 14 4 5 0\n"
    )
    events = Stream(folder(tmp_path), scenario, {4, 5}).finish()
    assert [e["at_ns"] for e in events if e["kind"] == "feedback"] == [3, 14]


@pytest.mark.parametrize("last", ["", "F 12 4 5 0\n", "F 14 4 5 1\n"])
def test_feedback_missing_early_or_wrong_fails(tmp_path, last):
    fixture(tmp_path)
    scenario = Scenario.model_validate({
        "id": "test", "end_ns": 100,
        "feedback": [{"output": 4, "input": 5, "delay_ns": 3, "inverted": True}],
    })
    (tmp_path / "lab.events").write_text(
        "trace-lab 1\nF 3 4 5 1\n" + last
    )
    with pytest.raises(ValueError):
        Stream(folder(tmp_path), scenario, {4}).finish()


def test_truncated_file_is_detected_after_poll(tmp_path):
    scenario = fixture(tmp_path)
    stream = Stream(folder(tmp_path), scenario, {4})
    stream.poll()
    (tmp_path / "tap.txt").write_text("")
    with pytest.raises(ValueError):
        stream.finish()


def test_same_size_rewrite_is_detected(tmp_path):
    scenario = fixture(tmp_path)
    stream = Stream(folder(tmp_path), scenario, {4})
    stream.poll()
    path = tmp_path / "tap.txt"
    path.write_text(path.read_text().replace("P 10 4 H", "P 10 4 L"))
    with pytest.raises(ValueError):
        stream.finish()


def test_script_application_and_tied_events_are_preserved(tmp_path):
    fixture(tmp_path)
    scenario = Scenario.model_validate({
        "id": "test", "end_ns": 100, "inputs": [{"at_ns": 9, "gpio": 4, "level": 1}],
    })
    (tmp_path / "lab.events").write_text("trace-lab 1\nI 10 4 1\n")
    events = Stream(folder(tmp_path), scenario, {4}).finish()
    assert [event["kind"] for event in events if event["at_ns"] == 10] == ["gpio", "input", "uart"]


def test_missing_initial_observation_fails(tmp_path):
    fixture(tmp_path)
    scenario = Scenario(id="test", end_ns=100, pulls={"4": 1})
    (tmp_path / "lab.events").write_text("trace-lab 1\n")
    with pytest.raises(ValueError):
        Stream(folder(tmp_path), scenario, {4}).finish()


def test_initial_pull_precedes_script_at_zero(tmp_path):
    fixture(tmp_path)
    scenario = Scenario.model_validate({
        "id": "test", "end_ns": 100, "pulls": {"4": 0},
        "inputs": [{"at_ns": 0, "gpio": 4, "level": 1}],
    })
    (tmp_path / "lab.events").write_text("trace-lab 1\nI 0 4 0\nI 0 4 1\n")
    assert [e["level"] for e in Stream(folder(tmp_path), scenario, {4}).finish()
            if e["kind"] == "input"] == [0, 1]


def test_script_at_zero_without_pull(tmp_path):
    fixture(tmp_path)
    scenario = Scenario.model_validate({
        "id": "test", "end_ns": 100, "inputs": [{"at_ns": 0, "gpio": 4, "level": 1}],
    })
    (tmp_path / "lab.events").write_text("trace-lab 1\nI 0 4 1\n")
    assert any(e["kind"] == "input" for e in Stream(folder(tmp_path), scenario, {4}).finish())


def test_boot_reset_does_not_offset_following_reset(tmp_path):
    scenario = fixture(tmp_path)
    (tmp_path / "tap.txt").write_text(
        "trace-tap 1\n" + initial_pads(g4="L N") + "R 0 f 1 1\nR 20 1 3 0\n"
    )
    events = Stream(folder(tmp_path), scenario, {4}).finish()
    assert [(e["at_ns"], e["detail"]) for e in events if e["kind"] == "reset"] == [(20, "SW")]
    assert [e["scope"] for e in events if e["kind"] == "reset"] == ["pro-cpu"]


def test_zero_time_non_origin_reset_is_retained(tmp_path):
    scenario = fixture(tmp_path)
    (tmp_path / "tap.txt").write_text(
        "trace-tap 1\n" + initial_pads(g4="L N") + "R 0 f 1 1\nR 0 1 12 1\n"
    )
    events = Stream(folder(tmp_path), scenario, {4}).finish()
    assert [(e["at_ns"], e["scope"], e["detail"]) for e in events if e["kind"] == "reset"] == [
        (0, "pro-cpu", "SW_CPU")
    ]


def test_initial_pulls_are_required_in_gpio_order(tmp_path):
    fixture(tmp_path)
    scenario = Scenario(id="test", end_ns=100, pulls={"4": 0, "5": 1})
    (tmp_path / "lab.events").write_text("trace-lab 1\nI 0 5 1\nI 0 4 0\n")
    with pytest.raises(ValueError):
        Stream(folder(tmp_path), scenario, {4}).finish()


def test_initial_pull_level_must_match_configuration(tmp_path):
    fixture(tmp_path)
    scenario = Scenario(id="test", end_ns=100, pulls={"4": 1})
    (tmp_path / "lab.events").write_text("trace-lab 1\nI 0 4 0\n")
    with pytest.raises(ValueError):
        Stream(folder(tmp_path), scenario, {4}).finish()


def test_polls_emit_each_trace_event_once(tmp_path):
    scenario = fixture(tmp_path)
    stream = Stream(folder(tmp_path), scenario, {4})
    first = stream.poll()
    with (tmp_path / "tap.txt").open("a") as file:
        file.write("P 20 4 L N gpio p\n")
    second = stream.poll()
    assert stream.poll() == []
    assert [e["at_ns"] for e in first + second if e["kind"] == "gpio"] == [0, 10, 20]
    assert len([e for e in first + second if e["kind"] == "uart"]) == 1
    assert [e for e in stream.finish() if e["kind"] == "gpio"] == [
        e for e in first + second if e["kind"] == "gpio"
    ]


@pytest.mark.parametrize("timestamp", [93, 99])
def test_missing_feedback_within_last_seven_ns_is_inconclusive(tmp_path, timestamp):
    fixture(tmp_path)
    scenario = Scenario.model_validate({
        "id": "test", "end_ns": 100,
        "feedback": [{"output": 4, "input": 5, "delay_ns": 0, "inverted": False}],
    })
    (tmp_path / "tap.txt").write_text(
        "trace-tap 1\n" + initial_pads(g4="L N") + "R 0 f 1 1\n"
        f"P {timestamp} 4 H N gpio p\n"
    )
    (tmp_path / "lab.events").write_text("trace-lab 1\nF 0 4 5 0\n")
    stream = Stream(folder(tmp_path), scenario, {4, 5})
    assert stream.inconclusive_feedback is False
    events = stream.finish()
    assert stream.inconclusive_feedback is True
    assert [event["at_ns"] for event in events if event["kind"] == "feedback"] == [0]


def test_missing_feedback_before_last_seven_ns_is_error(tmp_path):
    fixture(tmp_path)
    scenario = Scenario.model_validate({
        "id": "test", "end_ns": 100,
        "feedback": [{"output": 4, "input": 5, "delay_ns": 0, "inverted": False}],
    })
    (tmp_path / "tap.txt").write_text(
        "trace-tap 1\n" + initial_pads(g4="L N") + "R 0 f 1 1\nP 92 4 H N gpio p\n"
    )
    (tmp_path / "lab.events").write_text("trace-lab 1\nF 0 4 5 0\n")
    with pytest.raises(ValueError):
        Stream(folder(tmp_path), scenario, {4}).finish()


def test_wrong_feedback_near_cutoff_is_error(tmp_path):
    fixture(tmp_path)
    scenario = Scenario.model_validate({
        "id": "test", "end_ns": 100,
        "feedback": [{"output": 4, "input": 5, "delay_ns": 0, "inverted": False}],
    })
    (tmp_path / "tap.txt").write_text(
        "trace-tap 1\n" + initial_pads(g4="L N") + "R 0 f 1 1\nP 93 4 H N gpio p\n"
    )
    (tmp_path / "lab.events").write_text("trace-lab 1\nF 0 4 5 0\nF 96 4 5 0\n")
    with pytest.raises(ValueError):
        Stream(folder(tmp_path), scenario, {4}).finish()


def test_uart_keeps_bytes_across_read_boundary(tmp_path):
    scenario = fixture(tmp_path)
    output = b"x" * (64 * 1024 - 2) + b"READY"
    (tmp_path / "uart.log").write_bytes(output)
    stream = Stream(folder(tmp_path), scenario, {4})
    stream.poll()
    stream.finish()
    assert stream.serial == output
    check = Scenario(id="test", end_ns=100, checks=[{"kind": "serial", "contains": "READY"}])
    assert evaluate(check, [], serial=stream.serial)["status"] == "pass"


@pytest.mark.parametrize("change", ["rewrite", "truncate", "replace"])
def test_uart_change_after_poll_fails(tmp_path, change):
    scenario = fixture(tmp_path)
    stream = Stream(folder(tmp_path), scenario, {4})
    stream.poll()
    path = tmp_path / "uart.log"
    if change == "rewrite":
        path.write_bytes(b"x" * path.stat().st_size)
    elif change == "truncate":
        path.write_bytes(b"")
    else:
        replacement = tmp_path / "replacement"
        replacement.write_bytes(path.read_bytes())
        replacement.replace(path)
    with pytest.raises(ValueError):
        stream.finish()


@pytest.mark.parametrize(("mask", "restarted"), [("2", False), ("7", True), ("1", True)])
def test_restart_before_window_only_downgrades_serial(tmp_path, mask, restarted):
    fixture(tmp_path)
    scenario = Scenario.model_validate({
        "id": "test", "end_ns": 2_000_000_000, "observe_from_ns": 1_000_000_000,
        "checks": [{"kind": "serial", "contains": "READY"},
                   {"kind": "pulse", "gpio": 4, "min_ns": 10, "max_ns": 30}],
    })
    (tmp_path / "tap.txt").write_text(
        "trace-tap 1\n" + initial_pads(g4="L N") + "R 0 f 1 1\n"
        f"R 363000000 {mask} 3 3\n"
        "P 500000000 4 L N gpio p\n"
        "P 1100000000 4 H N gpio p\nP 1100000020 4 L N gpio p\n"
    )
    (tmp_path / "uart.log").write_bytes(b"READY")
    stream = Stream(folder(tmp_path), scenario, {4})
    events = stream.finish()
    assert stream.restarted is restarted
    result = evaluate(scenario, events, serial=stream.serial, restarted=stream.restarted)
    assert [row["status"] for row in result["checks"]] == [
        "unknown" if restarted else "pass", "pass",
    ]


def test_analog_event_parser():
    assert lab_events("trace-lab 1\nI 0 4 0\nA 1 34 1500\nF 2 4 5 1\n", 100)[1] == {
        "at_ns": 1, "kind": "analog", "pin": 34, "mv": 1500,
    }


@pytest.mark.parametrize("line", [
    "A 1 34", "A 1 34 0 1", "A 01 34 0", "A 1 034 0", "A 1 34 00",
    "A 1 31 0", "A 1 40 0", "A 1 34 3301", "A 1 34 -1",
    "A 1 34 0\nI 0 4 0",
])
def test_invalid_analog_events(line):
    with pytest.raises(ValueError):
        lab_events(f"trace-lab 1\n{line}\n", 100)


@pytest.mark.parametrize("records", [
    "", "A 19 34 1000\n", "A 20 34 999\n",
    "A 20 33 1000\n", "A 20 34 1000\nA 30 34 1000\n",
    "A 20 34 2000\nA 30 34 1000\n",
    "A 20 34 1000\nA 30 34 2000\nA 31 34 2000\n",
])
def test_invalid_analog_applications(tmp_path, records):
    fixture(tmp_path)
    model = Scenario(id="test", end_ns=100, analog=[
        {"at_ns": 20, "gpio": 34, "mv": 1000}, {"at_ns": 30, "gpio": 34, "mv": 2000},
    ])
    (tmp_path / "lab.events").write_text("trace-lab 1\n" + records)
    with pytest.raises(ValueError):
        Stream(folder(tmp_path), model, {4, 34}).finish()


def test_analog_poll_and_finish_among_digital_events(tmp_path):
    fixture(tmp_path)
    model = Scenario(id="test", end_ns=100, pulls={"4": 0},
                     inputs=[{"at_ns": 40, "gpio": 4, "level": 1}],
                     analog=[{"at_ns": 20, "gpio": 34, "mv": 1000}])
    path = tmp_path / "lab.events"
    path.write_text("trace-lab 1\nI 0 4 0\nA 20 34 1000\n")
    stream = Stream(folder(tmp_path), model, {4, 34})
    first = stream.poll()
    with path.open("a") as file:
        file.write("I 40 4 1\n")
    second = stream.poll()
    assert [e["kind"] for e in first + second if e["kind"] in ("input", "analog")] == [
        "input", "analog", "input",
    ]
    assert [e["kind"] for e in stream.finish() if e["kind"] in ("input", "analog")] == [
        "input", "analog", "input",
    ]


def test_analog_per_pin_order_and_filtering(tmp_path):
    fixture(tmp_path)
    model = Scenario(id="test", end_ns=100, analog=[
        {"at_ns": 30, "gpio": 34, "mv": 2000},
        {"at_ns": 10, "gpio": 33, "mv": 500},
        {"at_ns": 20, "gpio": 34, "mv": 1000},
    ])
    (tmp_path / "lab.events").write_text(
        "trace-lab 1\nA 10 33 500\nA 21 34 1000\nA 31 34 2000\n"
    )
    stream = Stream(folder(tmp_path), model, {4, 34})
    assert [event["pin"] for event in stream.poll() if event["kind"] == "analog"] == [34, 34]
    assert [event["mv"] for event in stream.finish() if event["kind"] == "analog"] == [1000, 2000]


@pytest.mark.parametrize("records", [
    "A 20 35 2000\nA 21 34 1000\n",
    "A 20 35 2000\nA 20 34 1000\n",
])
def test_analog_rejects_cross_pin_reordering(tmp_path, records):
    fixture(tmp_path)
    model = Scenario(id="test", end_ns=100, analog=[
        {"at_ns": 20, "gpio": 34, "mv": 1000},
        {"at_ns": 20, "gpio": 35, "mv": 2000},
    ])
    (tmp_path / "lab.events").write_text("trace-lab 1\n" + records)
    with pytest.raises(ValueError):
        Stream(folder(tmp_path), model, {34, 35}).finish()


def test_poll_after_finish_uses_verified_bytes(tmp_path):
    scenario = fixture(tmp_path)
    stream = Stream(folder(tmp_path), scenario, {4})
    stream.finish()
    with (tmp_path / "uart.log").open("ab") as output:
        output.write(b"unverified")
    events = stream.poll()
    assert stream.serial == b"password=secret\n"
    assert [event["detail"] for event in events if event["kind"] == "uart"] == ["16 bytes (untimed)"]
    assert stream.poll() == []


def test_poll_unchanged_skips_decoding_and_reports_sizes(tmp_path, monkeypatch):
    scenario = fixture(tmp_path)
    stream = Stream(folder(tmp_path), scenario, {4})
    stream.poll()
    monkeypatch.setattr(stream, '_tap', lambda *_: pytest.fail('decoded unchanged tap'))
    monkeypatch.setattr(stream, '_lab', lambda *_: pytest.fail('decoded unchanged lab'))
    assert stream.poll() == []
    assert stream.sizes() == {name: (tmp_path / name).stat().st_size for name in ('tap.txt', 'lab.events', 'uart.log')}


def test_partial_finish_ignores_incomplete_lines(tmp_path):
    scenario = fixture(tmp_path)
    with (tmp_path / 'tap.txt').open('a') as target:
        target.write('P 20 4')
    with (tmp_path / 'lab.events').open('a') as target:
        target.write('I 20 4')
    with pytest.raises(ValueError):
        Stream(folder(tmp_path), scenario, {4}).finish()
    assert Stream(folder(tmp_path), scenario, {4}).finish(partial=True)


def test_partial_finish_accepts_truncated_power_on_record(tmp_path):
    scenario = fixture(tmp_path)
    (tmp_path / "tap.txt").write_text("trace-tap 1\n" + initial_pads(g4="L N") + "R 0 f")
    with pytest.raises(ValueError):
        Stream(folder(tmp_path), scenario, {4}).finish()
    assert Stream(folder(tmp_path), scenario, {4}).finish(partial=True)


@pytest.mark.parametrize("scope,mask,restarted", [("pro-cpu", "1", True), ("app-cpu", "2", False)])
def test_zero_time_reset_blocks_checks_in_observation_window(tmp_path, scope, mask, restarted):
    fixture(tmp_path)
    scenario = Scenario(id="test", end_ns=100, checks=[
        {"kind": "level", "gpio": 4}, {"kind": "serial", "contains": "READY"},
    ])
    (tmp_path / "tap.txt").write_text(
        "trace-tap 1\n" + initial_pads(g4="H N") + f"R 0 f 1 1\nR 0 {mask} 12 12\n"
    )
    (tmp_path / "uart.log").write_bytes(b"READY")
    stream = Stream(folder(tmp_path), scenario, {4})
    events = stream.finish()
    assert [event["scope"] for event in events if event["kind"] == "reset"] == [scope]
    result = evaluate(scenario, events, serial=stream.serial)
    assert [check["status"] for check in result["checks"]] == ["unknown", "unknown"]
    assert stream.restarted is restarted


@pytest.mark.parametrize("pull,start_ns,recovery_ns,status", [
    ("N", 0, 10, "pass"), ("N", 0, 20, "pass"), ("N", 0, 30, "pass"),
    ("N", 20, 10, "pass"), ("N", 20, 20, "pass"), ("N", 20, 30, "pass"),
    ("U", 0, 10, "unknown"), ("U", 0, 20, "unknown"), ("U", 0, 30, "unknown"),
    ("U", 20, 10, "pass"), ("U", 20, 20, "unknown"), ("U", 20, 30, "unknown"),
    ("D", 0, 10, "unknown"), ("D", 0, 20, "unknown"), ("D", 0, 30, "unknown"),
    ("D", 20, 10, "pass"), ("D", 20, 20, "unknown"), ("D", 20, 30, "unknown"),
    ("X", 0, 10, "unknown"), ("X", 0, 20, "unknown"), ("X", 0, 30, "unknown"),
    ("X", 20, 10, "pass"), ("X", 20, 20, "unknown"), ("X", 20, 30, "unknown"),
])
def test_pulse_pull_recovery_must_precede_observation(tmp_path, pull, start_ns, recovery_ns, status):
    fixture(tmp_path)
    scenario = Scenario(id="test", end_ns=100, observe_from_ns=start_ns, pulls={"27": 1}, inputs=[
        {"at_ns": 0, "gpio": 27, "level": 1},
    ], checks=[{"kind": "pulse", "gpio": 25, "min_ns": 10, "max_ns": 30}])
    (tmp_path / "tap.txt").write_text(
        "trace-tap 1\n" + initial_pads() + "R 0 f 1 1\n"
        "P 0 27 Z X reset-oe c\n"
        f"P 5 25 Z {pull} reset-oe c\n"
        f"P {recovery_ns} 25 L N gpio c\nP 40 25 H N gpio p\nP 60 25 L N gpio p\n"
    )
    (tmp_path / "lab.events").write_text("trace-lab 1\nI 0 27 1\nI 0 27 1\n")
    stream = Stream(folder(tmp_path), scenario, {25, 27})
    events = stream.finish()
    assert evaluate(scenario, events)["status"] == status


def test_scoped_pull_annotations_only_for_observed_undriven_outputs(tmp_path):
    fixture(tmp_path)
    scenario = Scenario(id="test", end_ns=100)
    (tmp_path / "tap.txt").write_text(
        "trace-tap 1\n" + initial_pads() + "R 0 f 1 1\n"
        "P 5 4 Z U gpio c\nP 6 4 H D gpio c\nP 7 4 Z N gpio c\n"
        "P 8 5 Z U gpio c\nP 9 6 Z X gpio c\n"
    )
    (tmp_path / "lab.events").write_text("trace-lab 1\n")
    stream = Stream(folder(tmp_path), scenario, {4, 5}, output_pins={4, 6})
    polled = stream.poll()
    finished = stream.finish()
    assert [event for event in polled if event["kind"] != "uart"] == [
        event for event in finished if event["kind"] != "uart"
    ]
    unknown = [event for event in finished if event["kind"] == "unknown"]
    assert [{key: event[key] for key in ("at_ns", "kind", "gpio", "reason", "pull")} for event in unknown] == [{
        "at_ns": 5, "kind": "unknown", "gpio": 4, "reason": "undriven_pull", "pull": "U",
    }]


@pytest.mark.parametrize("check", [
    {"kind": "serial", "contains": "READY"},
    {"kind": "pulse", "gpio": 26, "min_ns": 10, "max_ns": 30},
])
def test_unmodeled_pull_on_feedback_source_blocks_scenario_pass(tmp_path, check):
    fixture(tmp_path)
    scenario = Scenario(id="test", end_ns=100, pulls={"27": 1}, feedback=[
        {"output": 25, "input": 27, "delay_ns": 1, "inverted": False},
    ], checks=[check])
    (tmp_path / "tap.txt").write_text(
        "trace-tap 1\n" + initial_pads(g25="Z X", g26="L N") + "R 0 f 1 1\n"
        "P 10 25 H N gpio c\nP 20 26 H N gpio p\nP 40 26 L N gpio p\n"
    )
    (tmp_path / "lab.events").write_text("trace-lab 1\nI 0 27 1\nF 1 25 27 1\nF 11 25 27 1\n")
    (tmp_path / "uart.log").write_bytes(b"READY")
    stream = Stream(folder(tmp_path), scenario, {25, 26, 27})
    assert evaluate(scenario, stream.finish(), serial=stream.serial)["status"] == "unknown"
