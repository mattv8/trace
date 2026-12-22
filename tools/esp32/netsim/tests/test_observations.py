import json

import pytest
from netsim import observations
from netsim.observations import SCHEMA, ObservationError, Observer
from netsim.peer import Message
from netsim.uart import UartLine

SUITE = "a" * 64
DRIVER = "b" * 64
ORIGIN = 100.0


def _observer(tmp_path, **kwargs):
    return Observer(tmp_path / "observations.jsonl", clock=lambda: ORIGIN, **kwargs)


def _rows(tmp_path):
    return [json.loads(line) for line in (tmp_path / "observations.jsonl").read_text().splitlines()]


def _started(tmp_path, **kwargs):
    observer = _observer(tmp_path, **kwargs)
    observer.start("hello", SUITE, DRIVER)
    return observer


def test_envelope_and_core_rows_have_the_contract_keys(tmp_path):
    def view(message):
        return "acme/widget/state", "up"

    observer = _started(tmp_path, view_message=view)
    observer.step("ready", at=ORIGIN + 1)
    observer.uart(UartLine("reply", 7, {"ok": True}, 3, ORIGIN + 1.5))
    observer.uart_sent("command", 4, at=ORIGIN + 2)
    observer.mqtt(Message("acme/widget/state", b"up", 1, True, received_at=ORIGIN + 2.5))
    observer.mqtt_sent(Message("acme/widget/state", b"up", 1, True), at=ORIGIN + 3)
    observer.mqtt_session("connected", None, ORIGIN + 3.5)
    observer.control("stop-broker", "requested", 1, at=ORIGIN + 4)
    observer.record("tick", at=ORIGIN + 4.5, count=3, label="ok", items=[1, None], nested={"a": [True]})
    observer.end_complete(at=ORIGIN + 5)
    observer.close()
    rows = _rows(tmp_path)
    assert [row["kind"] for row in rows] == ["start", "step", "uart", "uart-sent", "mqtt", "mqtt-sent",
                                             "mqtt-session", "control", "tick", "end"]
    assert rows[0] == {"t_ns": 0, "kind": "start", "schema": SCHEMA, "scenario": "hello",
                       "suite_sha256": SUITE, "driver_sha256": DRIVER}
    assert rows[2] == {"t_ns": 1_500_000_000, "kind": "uart", "class": "reply", "virtual_ms": 7,
                       "fields": {"ok": True}, "len": 3}
    assert rows[4]["topic"] == "acme/widget/state" and rows[4]["payload"] == "up"
    assert rows[5]["reason_code"] is None and "payload" not in rows[5]
    assert rows[6] == {"t_ns": 3_500_000_000, "kind": "mqtt-session", "event": "connected", "reason_code": None}
    assert "role" not in json.dumps(rows)
    assert rows[-1] == {"t_ns": 5_000_000_000, "kind": "end", "status": "complete"}


def test_rows_are_canonical_json(tmp_path):
    observer = _started(tmp_path)
    observer.record("tick", at=ORIGIN + 1, b=1, a=2)
    observer.close()
    line = (tmp_path / "observations.jsonl").read_text().splitlines()[1]
    assert line == '{"a":2,"b":1,"kind":"tick","t_ns":1000000000}'


def test_start_is_first_and_once(tmp_path):
    observer = _observer(tmp_path)
    with pytest.raises(ObservationError):
        observer.step("early", at=ORIGIN)
    observer.start("hello", SUITE, DRIVER)
    with pytest.raises(ObservationError):
        observer.start("hello", SUITE, DRIVER)


def test_nothing_follows_end(tmp_path):
    observer = _started(tmp_path)
    observer.end_complete(at=ORIGIN + 1)
    with pytest.raises(ObservationError):
        observer.step("late", at=ORIGIN + 2)


def test_time_never_decreases(tmp_path):
    observer = _started(tmp_path)
    observer.step("second", at=ORIGIN + 2)
    with pytest.raises(ObservationError):
        observer.step("first", at=ORIGIN + 1)


def test_refuses_a_run_secret(tmp_path):
    observer = _started(tmp_path, forbidden=["planted-passphrase"])
    with pytest.raises(ObservationError):
        observer.record("tick", at=ORIGIN + 1, label="planted-passphrase")
    assert len(_rows(tmp_path)) == 1


@pytest.mark.parametrize("kind", ["start", "end", "uart", "mqtt", "Tick", "x" * 33, "tick_one"])
def test_refuses_reserved_or_malformed_kinds(tmp_path, kind):
    with pytest.raises(ObservationError):
        _started(tmp_path).record(kind, at=ORIGIN + 1, a=1)


@pytest.mark.parametrize("key", ["t_ns", "kind", "Key", "a-b", "x" * 33])
def test_refuses_reserved_or_malformed_keys(tmp_path, key):
    with pytest.raises(ObservationError):
        _started(tmp_path).record("tick", at=ORIGIN + 1, **{key: 1})


@pytest.mark.parametrize("value", [
    1.5, b"bytes", "é", "x" * 129, 2**63, -2**63 - 1, {"Upper": 1}, [[[[1]]]],
])
def test_refuses_values_outside_the_rules(tmp_path, value):
    with pytest.raises(ObservationError):
        _started(tmp_path).record("tick", at=ORIGIN + 1, value=value)


def test_accepts_the_edges_of_the_rules(tmp_path):
    observer = _started(tmp_path)
    observer.record("tick", at=ORIGIN + 1, big=2**63 - 1, small=-2**63, text="x" * 128, deep=[[[1]]], none=None)
    observer.close()
    assert _rows(tmp_path)[1]["deep"] == [[[1]]]


def test_refuses_a_row_longer_than_4096_bytes(tmp_path):
    with pytest.raises(ObservationError):
        _started(tmp_path).record("tick", at=ORIGIN + 1, text=["x" * 128] * 40)


def test_refuses_an_unknown_control_action_and_phase(tmp_path):
    observer = _started(tmp_path)
    with pytest.raises(ObservationError):
        observer.control("reboot", "requested", 1, at=ORIGIN + 1)
    with pytest.raises(ObservationError):
        observer.control("stop-broker", "maybe", 1, at=ORIGIN + 1)


def test_refuses_a_malformed_digest_at_start(tmp_path):
    with pytest.raises(ObservationError):
        _observer(tmp_path).start("hello", "AB" * 32, DRIVER)


def test_refuses_a_malformed_step_name(tmp_path):
    with pytest.raises(ObservationError):
        _started(tmp_path).step("Bad Name", at=ORIGIN + 1)


def test_refuses_an_unknown_session_event(tmp_path):
    with pytest.raises(ObservationError):
        _started(tmp_path).mqtt_session("reconnected", None, ORIGIN + 1)


def test_mqtt_rows_take_the_label_and_value_of_the_view(tmp_path):
    def view(message):
        return "other", None

    observer = _started(tmp_path, view_message=view)
    observer.mqtt(Message("anything/at/all", b"secret-looking", 0, False, received_at=ORIGIN + 1))
    observer.close()
    row = _rows(tmp_path)[1]
    assert row["topic"] == "other" and row["payload"] is None and row["payload_len"] == 14


def test_the_default_view_writes_other_and_null(tmp_path):
    observer = _started(tmp_path)
    observer.mqtt(Message("x/y", b"z", 0, False, received_at=ORIGIN + 1))
    observer.close()
    assert _rows(tmp_path)[1]["topic"] == "other"


def test_the_file_is_created_exclusively(tmp_path):
    _started(tmp_path).close()
    with pytest.raises(FileExistsError):
        _observer(tmp_path)


def test_refuses_the_row_that_passes_the_host_readers_line_limit(tmp_path):
    observer = _started(tmp_path)
    for index in range(observations.MAX_LINES - 1):
        observer.record("tick", at=ORIGIN + 1, n=index)
    with pytest.raises(ObservationError):
        observer.record("tick", at=ORIGIN + 1, n=0)
    observer.close()
    assert len(_rows(tmp_path)) == observations.MAX_LINES


def test_refuses_the_row_that_passes_the_host_readers_size_limit(tmp_path):
    observer = _started(tmp_path)
    written = 0
    with pytest.raises(ObservationError):
        while True:
            observer.record("tick", at=ORIGIN + 1, text=["x" * 128] * 29)  # about 3,800 bytes, under the line limit
            written += 1
    observer.close()
    assert (tmp_path / "observations.jsonl").stat().st_size <= observations.MAX_BYTES
    assert written > 1000


def test_the_limits_are_the_host_readers_where_the_host_package_imports(tmp_path):
    try:
        from tracecad.esp32 import observations as host
    except ImportError:
        return  # the simulator's own environment does not carry the host package
    assert (observations.MAX_BYTES, observations.MAX_LINES, observations.MAX_LINE_BYTES) == (
        host.MAX_BYTES, host.MAX_LINES, host.MAX_LINE_BYTES)
