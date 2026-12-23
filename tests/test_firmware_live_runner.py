import hashlib
import inspect
import sqlite3
import time
from types import SimpleNamespace

import pytest
from esp32_fixtures import initial_pads
from firmware_fakes import FakeBackend
from test_firmware_runner import RunnerStore, prepared_runner, write_trace

from tracecad.firmware import execution, runner
from tracecad.firmware import ledger as ledger_module
from tracecad.firmware.live import LiveStore
from tracecad.firmware.live_view import LiveView
from tracecad.firmware.models import Scenario
from tracecad.firmware.qualification import digest
from tracecad.firmware.service import ledger_for


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr(runner, "PUMP_SECONDS", 0, raising=False)


def prepared(tmp_path, kind="live"):
    store = RunnerStore(tmp_path)
    ledger = ledger_for(store, "test")
    flash = b"x" * (4 * 1024 * 1024)
    image = hashlib.sha256(flash).hexdigest()
    (ledger.root / "images").mkdir()
    (ledger.root / "images" / image).write_bytes(flash)
    ledger.assign(store.revision, "U1", "esp32-mini-1-n4", image)
    scenario = ({"id": "power-on", "end_ns": 100} if kind == "start" else
                {"id": "live", "end_ns": 60_000_000_000, "pulls": {"32": 1}})
    scenario = Scenario.model_validate(scenario).model_dump(mode="json", exclude_none=True)
    run = ledger.enqueue_session(store.revision, digest(store.design), "U1", scenario, kind, "local")
    return store, ledger, run


def trace(root, serial=b"private marker"):
    (root.path / "tap.txt").write_text("trace-tap 1\n" + initial_pads(g27="H N") + "R 0 f 1 1\n")
    (root.path / "lab.events").write_text("trace-lab 1\nI 0 32 1\n")
    (root.path / "uart.log").write_bytes(serial)


def check(ledger, run, reason):
    result = ledger.get(run["id"])
    assert result["status"] == "unknown"
    assert len(result["checks"]) == 1
    row = result["checks"][0]
    assert {key: value for key, value in row.items() if key != "elapsed_ms"} == {
        "kind": "session", "status": "unknown", "detail": reason
    }


def test_start_and_qualification_options(tmp_path):
    store, ledger, run = prepared(tmp_path / "start", "start")

    def start(root, image, end_ns, pump, *_):
        trace(root, b"start")
        (root.path / "lab.events").write_text("trace-lab 1\n")
        return "engine"

    backend = FakeBackend(start)
    assert runner.run_one(store, "test", "local", backend)
    assert ledger.get(run["id"])["status"] == "unknown"
    assert ledger.get(run["id"])["checks"] == []
    assert ledger.serial(run["id"])["text"] == "start"
    assert backend.options == [{}]
    store, ledger, run = prepared_runner(tmp_path / "qualification", "qualification")
    backend = FakeBackend(lambda root, *args: (write_trace(root), "engine")[1])
    assert runner.run_one(store, "test", "local", backend)
    assert backend.options == [{}]
    assert ledger.get(run["id"])["status"] == "pass"


def test_stop_and_partial_lines_and_privacy(tmp_path, caplog):
    store, ledger, run = prepared(tmp_path)
    live = LiveStore(ledger.root)

    def execute(root, image, end_ns, pump, *_):
        trace(root)
        live.request_stop(run["id"])
        assert pump() is execution.STOP
        with (root.path / "tap.txt").open("a") as output:
            output.write("P 3")
        with (root.path / "lab.events").open("a") as output:
            output.write("I 3")
        return "engine"

    backend = FakeBackend(execute)
    assert runner.run_one(store, "test", "local", backend)
    assert backend.options == [{"realtime": True}]
    check(ledger, run, "stopped")
    assert ledger.serial(run["id"])["text"] == "private marker"
    assert live.read(run["id"], 0)["data"] == b"private marker"
    assert live.session(run["id"])["began"] is not None
    assert live.session(run["id"])["ended"] is not None
    assert live.session(run["id"])["reason"] == "stopped"
    assert "private marker" not in caplog.text
    assert "private marker" not in str(ledger.get(run["id"]))
    assert "private marker" not in str(ledger.trace(run["id"]))


def test_stop_before_begin_is_held(tmp_path):
    store, ledger, run = prepared(tmp_path)
    live = LiveStore(ledger.root)

    def execute(root, image, end_ns, pump, *_):
        (root.path / "tap.txt").write_bytes(b"")
        (root.path / "lab.events").write_bytes(b"")
        (root.path / "uart.log").write_bytes(b"")
        live.request_stop(run["id"])
        assert pump() == []
        trace(root)
        assert pump() is execution.STOP
        return "engine"

    assert runner.run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, "stopped")


def test_queued_stop_skips_staging(tmp_path):
    store, ledger, run = prepared(tmp_path)
    live = LiveStore(ledger.root)
    live.create(run["id"])
    live.request_stop(run["id"])
    backend = FakeBackend()
    assert runner.run_one(store, "test", "local", backend)
    assert backend.options == []
    check(ledger, run, "stopped")
    assert ledger.get(run["id"])["engine"] == ""
    assert not list(ledger.root.glob("trace-firmware-*"))


@pytest.mark.parametrize(("setting", "value", "reason"), [
    ("LIVE_SECONDS", 0, "limit"), ("UNATTENDED_SECONDS", -1, "unattended"),
    ("MAX_LIVE_TAP_BYTES", 1, "pin-limit"), ("MAX_LIVE_SERIAL_BYTES", 1, "output-limit"),
])
def test_live_limits(tmp_path, monkeypatch, setting, value, reason):
    store, ledger, run = prepared(tmp_path)
    monkeypatch.setattr(runner, setting, value, raising=False)

    def execute(root, image, end_ns, pump, *_):
        trace(root)
        assert pump() is execution.STOP
        return "engine"

    assert runner.run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, reason)
    assert LiveStore(ledger.root).session(run["id"])["reason"] == reason


def test_event_capacity_is_normal_end(tmp_path, monkeypatch):
    store, ledger, run = prepared(tmp_path)
    monkeypatch.setattr(ledger_module, "MAX_EVENTS", 2)

    def execute(root, image, end_ns, pump, *_):
        trace(root)
        assert pump() is execution.STOP
        return "engine"

    assert runner.run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, "pin-limit")


def test_capacity_during_drain_is_normal_end(tmp_path, monkeypatch):
    store, ledger, run = prepared(tmp_path)
    original_append = ledger.append
    calls = []

    def append(run_id, events):
        calls.append(events)
        if len(calls) > 1:
            raise ledger_module.CapacityReached("event capacity reached")
        original_append(run_id, events)

    monkeypatch.setattr(runner, "ledger_for", lambda *_: ledger)
    monkeypatch.setattr(ledger, "append", append)

    def execute(root, image, end_ns, pump, *_):
        trace(root)
        assert pump() == []
        with (root.path / "tap.txt").open("a") as output:
            output.write("P 20 27 L N gpio p\n")
        return "engine"

    assert runner.run_one(store, "test", "local", FakeBackend(execute))
    assert len(calls) == 2
    check(ledger, run, "pin-limit")


def test_natural_end(tmp_path):
    store, ledger, run = prepared(tmp_path)
    backend = FakeBackend(lambda root, *args: (trace(root), "engine")[1])
    assert runner.run_one(store, "test", "local", backend)
    check(ledger, run, "limit")
    assert LiveStore(ledger.root).read(run["id"], 0)["data"] == b"private marker"


def test_live_commands(tmp_path):
    store, ledger, run = prepared(tmp_path)
    live = LiveStore(ledger.root)

    def execute(root, image, end_ns, pump, *_):
        trace(root)
        assert pump() == []
        ledger.inject(run["id"], 32, 0)
        assert pump() == [b"I 32 0\n"]
        with (root.path / "lab.events").open("a") as output:
            output.write("I 20 32 0\n")
        assert pump() == []
        ledger.inject(run["id"], 32, 1)
        assert pump() == [b"I 32 1\n"]
        live.request_stop(run["id"])
        assert pump() is execution.STOP
        return "engine"

    assert runner.run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, "stopped")


def test_pump_pause_live_not_qualification(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "PUMP_SECONDS", 0.05)
    durations = []
    store, ledger, run = prepared(tmp_path / "live")

    def execute(root, image, end_ns, pump, *_):
        trace(root)
        pump()
        before = time.monotonic()
        pump()
        durations.append(time.monotonic() - before)
        return "engine"

    runner.run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, "limit")
    assert durations.pop() >= 0.05
    store, ledger, run = prepared_runner(tmp_path / "qualification", "qualification")

    def execute_qualification(root, image, end_ns, pump, *_):
        write_trace(root)
        pump()
        before = time.monotonic()
        pump()
        durations.append(time.monotonic() - before)
        return "engine"

    runner.run_one(store, "test", "local", FakeBackend(execute_qualification))
    assert ledger.get(run["id"])["status"] == "pass"
    assert durations.pop() < 0.05


def test_execution_error_does_not_end_session(tmp_path):
    store, ledger, run = prepared(tmp_path)

    def fail(*args):
        raise ValueError("failure")

    assert runner.run_one(store, "test", "local", FakeBackend(fail))
    assert ledger.get(run["id"])["status"] == "error"
    assert LiveStore(ledger.root).session(run["id"])["ended"] is None


@pytest.mark.parametrize(("record", "count"), [
    ("P 1 27 L N gpio p\n", 10001),
    ("R 1 1 3 0\n", 1025),
    ("U 1 gpio 0 0\n", 1025),
])
@pytest.mark.parametrize("kind", ["live", "qualification"])
def test_tap_burst_capacity(tmp_path, monkeypatch, record, count, kind):
    from tracecad.firmware import stream

    monkeypatch.setattr(stream, "_CHUNK", 1024 * 1024)
    if kind == "live":
        store, ledger, run = prepared(tmp_path)
    else:
        store, ledger, run = prepared_runner(tmp_path, "qualification")

    def execute(root, image, end_ns, pump, *_):
        if kind == "live":
            trace(root)
        else:
            write_trace(root)
            (root.path / "uart.log").write_bytes(b"private marker")
        with (root.path / "tap.txt").open("a") as output:
            output.write(record * count)
        result = pump()
        if kind == "live":
            assert result is execution.STOP
        return "engine"

    assert runner.run_one(store, "test", "local", FakeBackend(execute))
    if kind == "live":
        check(ledger, run, "pin-limit")
        assert ledger.serial(run["id"])["text"] == "private marker"
    else:
        assert ledger.get(run["id"])["status"] == "error"


@pytest.mark.parametrize("stop", [False, True])
def test_tap_burst_after_last_pump(tmp_path, stop):
    store, ledger, run = prepared(tmp_path)
    live = LiveStore(ledger.root)

    def execute(root, image, end_ns, pump, *_):
        trace(root)
        assert pump() == []
        if stop:
            live.request_stop(run["id"])
            assert pump() is execution.STOP
        with (root.path / "tap.txt").open("a") as output:
            output.write("P 1 27 L N gpio p\n" * 10001)
        return "engine"

    assert runner.run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, "pin-limit")
    assert ledger.serial(run["id"])["text"] == "private marker"


def test_live_end_database_failure_is_best_effort(tmp_path, monkeypatch, caplog):
    store, ledger, run = prepared(tmp_path)

    def fail(*args):
        raise sqlite3.OperationalError("private database detail")

    monkeypatch.setattr(LiveStore, "end", fail)
    backend = FakeBackend(lambda root, *args: (trace(root), "engine")[1])
    assert runner.run_one(store, "test", "local", backend)
    check(ledger, run, "limit")
    assert len(caplog.records) == 1
    assert "OperationalError" in caplog.text
    assert "private database detail" not in caplog.text


@pytest.mark.parametrize("reason", ["stopped", "limit"])
def test_live_duration_is_durable_and_matches_view(tmp_path, monkeypatch, reason):
    store, ledger, run = prepared(tmp_path)
    live = LiveStore(ledger.root)
    clock = [100.0]
    monkeypatch.setattr(runner, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time, sleep=time.sleep))

    def execute(root, image, end_ns, pump, *_):
        trace(root)
        assert pump() == []
        clock[0] += 2.5
        if reason == "stopped":
            live.request_stop(run["id"])
            assert pump() is execution.STOP
        return "engine"

    assert runner.run_one(store, "test", "local", FakeBackend(execute))
    check_row = ledger.get(run["id"])["checks"][0]
    assert check_row["detail"] == reason
    assert check_row["elapsed_ms"] == 2500
    assert LiveView(ledger.root, run["id"], True, {}).answer(0, 0)["session"]["elapsed_ms"] == 2500


def test_queued_cancellation_has_no_duration(tmp_path):
    store, ledger, run = prepared(tmp_path)
    live = LiveStore(ledger.root)
    live.create(run["id"])
    live.request_stop(run["id"])
    assert runner.run_one(store, "test", "local", FakeBackend())
    assert "elapsed_ms" not in ledger.get(run["id"])["checks"][0]
    assert LiveView(ledger.root, run["id"], True, {}).answer(0, 0)["session"]["elapsed_ms"] is None


def test_duration_is_capped_at_live_limit(tmp_path, monkeypatch):
    store, ledger, run = prepared(tmp_path)
    clock = [100.0]
    monkeypatch.setattr(runner, "LIVE_SECONDS", 1)
    monkeypatch.setattr(runner, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time, sleep=time.sleep))

    def execute(root, image, end_ns, pump, *_):
        trace(root)
        assert pump() == []
        clock[0] += 2.5
        assert pump() is execution.STOP
        clock[0] += 5
        return "engine"

    assert runner.run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(run["id"])["checks"][0]["elapsed_ms"] == 1000


def test_pump_and_drain_have_named_boundaries():
    source = inspect.getsource(runner.run_one)
    assert "def paced_pump(" in source
    assert "def drain(" in source
