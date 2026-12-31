import pytest

from tests.esp32_fixtures import initial_pads
from tracecad.firmware import checking
from tracecad.firmware.adapter import lab_script
from tracecad.firmware.ledger import Ledger
from tracecad.firmware.models import Scenario, check_evidence, evaluate
from tracecad.firmware.recorder import Recorder, SerialMatches


class Stage:
    def __init__(self, path):
        self.path = path

    def open(self, name):
        return (self.path / name).open("rb")

    def forget(self, name, offset):
        pass

    def clock(self):
        return 1_000_000


def record(tmp_path, scenario, lab, serial):
    (tmp_path / "tap.txt").write_text("trace-tap 1\n" + initial_pads() + "R 0 f 1 1\n")
    (tmp_path / "lab.events").write_text("trace-lab 1\n" + lab)
    (tmp_path / "uart.log").write_bytes(serial)
    recorder = Recorder(Stage(tmp_path), scenario, set())
    list(recorder.finish(False))
    return evaluate(scenario, [], serial=recorder.serial_matches)


def test_bounded_timed_state_survives_checker_process(tmp_path):
    scenario = Scenario.model_validate({
        "id": "uart", "end_ns": 1_000_000,
        "uart": [{"at_ns": 0, "uart": 0, "baud": 115200, "hex": "700a"}],
        "checks": [{"kind": "serial", "contains": "ok", "after_ns": 173612}],
    })
    (tmp_path / "tap.txt").write_text("trace-tap 1\n" + initial_pads() + "R 0 f 1 1\n")
    (tmp_path / "lab.events").write_text("trace-lab 1\nU 86806 112\nU 173612 10\nT 200000 111\nT 200001 107\n")
    (tmp_path / "uart.log").write_bytes(b"ok")
    recorder = Recorder(Stage(tmp_path), scenario, set())
    list(recorder.finish(False))
    ledger = Ledger(tmp_path)
    revision = "a" * 32
    ledger.assign(revision, "U1", "tinypico", "c" * 64)
    run = ledger.enqueue_session(revision, "b" * 64, "U1", {"id": "s"}, "start", "local")
    ledger.claim("local", run["id"])
    assert checking.check(tmp_path, run["id"], scenario, recorder, lambda: None)["status"] == "pass"


@pytest.mark.parametrize(("serial", "timed", "untimed"), [
    (b"", ["fail", "pass"], ["unknown", "unknown"]),
    (b"po", ["fail", "pass"], ["unknown", "unknown"]),
    (b"pong", ["pass", "fail"], ["pass", "fail"]),
    (b"other", ["fail", "pass"], ["fail", "pass"]),
])
def test_complete_timed_windows_are_decided_by_membership(tmp_path, serial, timed, untimed):
    scenario = Scenario.model_validate({
        "id": "uart", "end_ns": 1_000_000,
        "uart": [{"at_ns": 0, "uart": 0, "baud": 115200, "hex": "700a"}],
        "checks": [
            {"kind": "serial", "contains": "pong", "after_ns": 173612},
            {"kind": "serial", "excludes": "pong", "after_ns": 173612},
            {"kind": "serial", "contains": "pong"},
            {"kind": "serial", "excludes": "pong"},
        ],
    })
    (tmp_path / "tap.txt").write_text("trace-tap 1\n" + initial_pads() + "R 0 f 1 1\n")
    tx = "".join(f"T {200000 + index} {byte}\n" for index, byte in enumerate(serial))
    (tmp_path / "lab.events").write_text("trace-lab 1\nU 86806 112\nU 173612 10\n" + tx)
    (tmp_path / "uart.log").write_bytes(serial)
    recorder = Recorder(Stage(tmp_path), scenario, set())
    list(recorder.finish(False))
    ledger = Ledger(tmp_path)
    revision = "a" * 32
    ledger.assign(revision, "U1", "tinypico", "c" * 64)
    run = ledger.enqueue_session(revision, "b" * 64, "U1", {"id": "s"}, "start", "local")
    ledger.claim("local", run["id"])
    result = checking.check(tmp_path, run["id"], scenario, recorder, lambda: None)
    assert [check["status"] for check in result["checks"]] == timed + untimed


def test_split_uart_writes_are_serialized_at_byte_completion():
    scenario = Scenario.model_validate({
        "id": "uart", "end_ns": 1_000_000,
        "uart": [{"at_ns": 0, "uart": 0, "baud": 115200, "hex": "7069"},
                 {"at_ns": 200_000, "uart": 0, "baud": 115200, "hex": "6e670a"}],
        "checks": [{"kind": "serial", "contains": "pong", "after_ns": 460_418}],
    })
    assert lab_script(scenario, {"pins": {}}) == (
        "U 86806 112\nU 173612 105\nU 286806 110\nU 373612 103\nU 460418 10\n"
    )
    with pytest.raises(ValueError):
        check_evidence(scenario)


@pytest.mark.parametrize("writes", [
    [{"at_ns": 0, "uart": 0, "baud": 115200, "hex": "AA"}],
    [{"at_ns": 0, "uart": 0, "baud": 9600, "hex": "aa"}],
    [{"at_ns": 0, "uart": 0, "baud": 115200, "hex": "a"}],
    [{"at_ns": 0, "uart": False, "baud": 115200, "hex": "aa"}],
    [{"at_ns": 0, "uart": 0, "baud": 115200.0, "hex": "aa"}],
    [{"at_ns": 0, "uart": 0, "baud": 115200, "hex": "aaaa"},
     {"at_ns": 100_000, "uart": 0, "baud": 115200, "hex": "aa"}],
])
def test_invalid_uart_writes_are_rejected(writes):
    with pytest.raises(ValueError):
        Scenario.model_validate({"id": "uart", "end_ns": 1_000_000, "uart": writes})


def test_timed_reply_requires_recorded_tx_after_boundary(tmp_path):
    scenario = Scenario.model_validate({
        "id": "uart", "end_ns": 1_000_000,
        "uart": [{"at_ns": 0, "uart": 0, "baud": 115200, "hex": "7069"},
                 {"at_ns": 200_000, "uart": 0, "baud": 115200, "hex": "6e670a"}],
        "checks": [{"kind": "serial", "contains": "pong", "after_ns": 460418}],
    })
    answer = record(tmp_path, scenario,
                    "U 86806 112\nU 173612 105\nU 286806 110\nU 373612 103\nU 460418 10\n"
                    "T 500000 112\nT 500001 111\nT 500002 110\nT 500003 103\n", b"pong")
    assert answer["status"] == "pass"


def test_missing_rx_echo_is_rejected(tmp_path):
    scenario = Scenario.model_validate({
        "id": "uart", "end_ns": 1_000_000,
        "uart": [{"at_ns": 0, "uart": 0, "baud": 115200, "hex": "700a"}],
        "checks": [{"kind": "serial", "contains": "ok", "after_ns": 173612}],
    })
    with pytest.raises(ValueError):
        record(tmp_path, scenario, "U 86806 112\nT 200000 111\nT 200001 107\n", b"ok")


def test_reply_before_boundary_cannot_pass(tmp_path):
    scenario = Scenario.model_validate({
        "id": "uart", "end_ns": 1_000_000,
        "uart": [{"at_ns": 0, "uart": 0, "baud": 115200, "hex": "700a"}],
        "checks": [{"kind": "serial", "contains": "ok", "after_ns": 173612}],
    })
    answer = record(tmp_path, scenario,
                    "T 100 111\nT 101 107\nU 86806 112\nU 173612 10\n", b"ok")
    assert answer["status"] == "fail"


@pytest.mark.parametrize(("tx_start", "status"), [(173612, "fail"), (173613, "pass")])
def test_reply_at_boundary_is_excluded(tmp_path, tx_start, status):
    scenario = Scenario.model_validate({
        "id": "uart", "end_ns": 1_000_000,
        "uart": [{"at_ns": 0, "uart": 0, "baud": 115200, "hex": "700a"}],
        "checks": [{"kind": "serial", "contains": "ok", "after_ns": 173612}],
    })
    lab = f"U 86806 112\nU 173612 10\nT {tx_start} 111\nT {tx_start + 1} 107\n"
    assert record(tmp_path, scenario, lab, b"ok")["status"] == status


def test_omitted_newline_and_no_reply_cannot_pass(tmp_path):
    scenario = Scenario.model_validate({
        "id": "uart", "end_ns": 1_000_000,
        "uart": [{"at_ns": 0, "uart": 0, "baud": 115200, "hex": "7069"},
                 {"at_ns": 200_000, "uart": 0, "baud": 115200, "hex": "6e67"}],
        "checks": [{"kind": "serial", "contains": "pong", "after_ns": 373612}],
    })
    answer = record(tmp_path, scenario, "U 86806 112\nU 173612 105\nU 286806 110\nU 373612 103\n", b"")
    assert answer["status"] == "fail"


@pytest.mark.parametrize(("lab", "raw"), [
    ("U 86806 112\nU 173612 10\nT 200000 111\n", b"ok"),
    ("U 86805 112\nU 173612 10\n", b""),
    ("U 86806 112\nU 86807 112\nU 173612 10\n", b""),
    ("U 86806 112\nU 173612 11\n", b""),
])
def test_bad_echo_or_tx_mismatch_is_rejected(tmp_path, lab, raw):
    scenario = Scenario.model_validate({
        "id": "uart", "end_ns": 1_000_000,
        "uart": [{"at_ns": 0, "uart": 0, "baud": 115200, "hex": "700a"}],
    })
    with pytest.raises(ValueError):
        record(tmp_path, scenario, lab, raw)


def test_partial_timed_record_is_never_verified(tmp_path):
    scenario = Scenario.model_validate({
        "id": "uart", "end_ns": 1_000_000,
        "uart": [{"at_ns": 0, "uart": 0, "baud": 115200, "hex": "700a"}],
        "checks": [{"kind": "serial", "contains": "ok", "after_ns": 173612},
                   {"kind": "serial", "excludes": "ok", "after_ns": 173612}],
    })
    (tmp_path / "tap.txt").write_text("trace-tap 1\n" + initial_pads() + "R 0 f 1 1\n")
    (tmp_path / "lab.events").write_text("trace-lab 1\nU 86806 112\nU 173612 10\nT 200000 111\nT 200001 107\n")
    (tmp_path / "uart.log").write_bytes(b"ok")
    recorder = Recorder(Stage(tmp_path), scenario, set())
    list(recorder.finish(True))
    restored = SerialMatches.restored(recorder.serial_matches.stored())
    assert evaluate(scenario, [], serial=restored)["status"] == "unknown"
    ledger = Ledger(tmp_path)
    revision = "a" * 32
    ledger.assign(revision, "U1", "tinypico", "c" * 64)
    run = ledger.enqueue_session(revision, "b" * 64, "U1", {"id": "s"}, "start", "local")
    ledger.claim("local", run["id"])
    result = checking.check(tmp_path, run["id"], scenario, recorder, lambda: None)
    assert [check["status"] for check in result["checks"]] == ["unknown", "unknown"]
