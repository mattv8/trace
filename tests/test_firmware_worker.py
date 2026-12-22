import base64
import sys
from contextlib import contextmanager
from types import SimpleNamespace

from esp32_fixtures import initial_pads

from tracecad.firmware import runner, worker
from tracecad.firmware.service import Lab


def test_run_one_returns_false_when_queue_empty(monkeypatch):
    class EmptyLedger:
        def claim(self, origin):
            assert origin == "local"

    monkeypatch.setattr(runner, "ledger_for", lambda store, name: EmptyLedger())
    assert runner.run_one(object(), "project", "local", "image") is False


class Store:
    revision = "a" * 32

    def __init__(self, root):
        self.root = root
        self.design = {"name": "test", "components": [
            {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "signal"}}
        ]}

    def inspect(self, name, revision=None):
        return {"revision": revision or self.revision, "design": self.design}

    def evidence_dir(self, name):
        return self.root / "firmware-evidence"

    @contextmanager
    def firmware_write(self, name, expected, capability):
        yield self.design


def test_run_publishes_validated_stream_and_evaluates(tmp_path, monkeypatch):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {
        "id": "functional", "end_ns": 100, "checks": [{"kind": "level", "gpio": 32}],
    })
    run = lab.run("test", store.revision, "U1", "functional")
    first = {"at_ns": 0, "kind": "gpio", "gpio": 32, "level": 0}
    last = {"at_ns": 99, "kind": "gpio", "gpio": 32, "level": 1}

    class Stream:
        inconclusive_feedback = False

        def __init__(self, root, scenario, pins):
            assert (root / "flash.bin").stat().st_size == 4 * 1024 * 1024
            assert (root / "efuse.bin").is_file()
            assert (root / "lab.script").is_file()
            self.batches = iter([[first], [last], []])

        def poll(self):
            return next(self.batches)

        def finish(self):
            return [first, last]

    monkeypatch.setitem(sys.modules, "tracecad.firmware.stream", SimpleNamespace(Stream=Stream))
    def execute(root, image, end_ns, pump):
        assert pump() == []
        return "sha256:" + "b" * 64
    monkeypatch.setattr(runner.execution, "execute", execute)
    assert runner.run_one(store, "test", "local", "qemu") is True
    assert lab.status("test", run["id"])["status"] == "pass"
    assert lab.trace("test", run["id"])["events"] == [first, last]


def test_execution_error_does_not_leak_diagnostics(tmp_path, monkeypatch):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {"id": "functional", "end_ns": 100})
    run = lab.run("test", store.revision, "U1", "functional")
    monkeypatch.setitem(sys.modules, "tracecad.firmware.stream",
                        SimpleNamespace(Stream=lambda *args: object()))
    def execute(*args):
        raise ValueError("secret diagnostics")
    monkeypatch.setattr(runner.execution, "execute", execute)
    runner.run_one(store, "test", "local", "qemu")
    result = lab.status("test", run["id"])
    assert result["status"] == "error"
    assert "secret" not in str(result)
    assert result["checks"] == [{"status": "error", "detail": "worker execution failed"}]


def test_interleaved_stream_and_lost_events(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.design["components"][0]["pins"]["15"] = "stimulus"
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {
        "id": "functional", "end_ns": 100,
        "inputs": [{"at_ns": 10, "gpio": 27, "level": 1}],
        "checks": [{"kind": "level", "gpio": 32, "level": 1}],
    })
    tap = {"at_ns": 20, "kind": "gpio", "gpio": 32, "level": 0}
    inp = {"at_ns": 10, "kind": "input", "gpio": 27, "level": 1}
    uart = {"at_ns": 20, "kind": "uart", "detail": "1 bytes (untimed)"}
    final_uart = {"at_ns": 20, "kind": "uart", "detail": "2 bytes (untimed)"}
    batches = [[tap, uart], [inp, uart], []]
    complete = [inp, tap, final_uart]

    class Stream:
        inconclusive_feedback = False

        def __init__(self, *args):
            self.batches = iter(batches)

        def poll(self):
            return next(self.batches)

        def finish(self):
            return complete

    monkeypatch.setitem(sys.modules, "tracecad.firmware.stream", SimpleNamespace(Stream=Stream))
    def execute(root, image, end_ns, pump):
        pump()
        return "engine"
    monkeypatch.setattr(runner.execution, "execute", execute)
    run = lab.run("test", store.revision, "U1", "functional")
    runner.run_one(store, "test", "local", "qemu")
    assert lab.status("test", run["id"])["status"] == "fail"
    assert lab.trace("test", run["id"])["events"] == [tap, uart, inp, uart]

    complete = [tap]
    lost = lab.run("test", store.revision, "U1", "functional")
    runner.run_one(store, "test", "local", "qemu")
    result = lab.status("test", lost["id"])
    assert result["status"] == "error"
    assert result["checks"][0]["status"] == "error"


def test_same_stream_tie_order_is_preserved():
    first = {"at_ns": 10, "kind": "gpio", "gpio": 32, "level": 0}
    second = {"at_ns": 10, "kind": "gpio", "gpio": 32, "level": 1}
    assert runner._streams_match([first, second], [first, second])
    assert not runner._streams_match([first, second], [second, first])


def test_drain_large_completed_stream(tmp_path, monkeypatch):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {
        "id": "functional", "end_ns": 100000,
        "checks": [{"kind": "level", "gpio": 32, "level": 1}],
    })
    run = lab.run("test", store.revision, "U1", "functional")

    def execute(root, image, end_ns, pump):
        records = "".join(f"P {i} 32 H N gpio p\n" for i in range(1, 5001))
        assert len(records) > 65536
        (root / "tap.txt").write_text("trace-tap 1\n" + initial_pads(g32="L N") + "R 0 f 1 1\n" + records)
        (root / "lab.events").write_text("trace-lab 1\n")
        (root / "uart.log").write_bytes(b"")
        return "engine"

    monkeypatch.setattr(runner.execution, "execute", execute)
    runner.run_one(store, "test", "local", "qemu")
    assert lab.status("test", run["id"])["status"] == "pass"
    cursor, count = 0, 0
    while True:
        page = lab.trace("test", run["id"], after=cursor)
        count += len(page["events"])
        if not page["more"]:
            break
        cursor = page["next"]
    assert count == 5001


def test_poll_visits_each_existing_ledger_once(tmp_path, monkeypatch):
    class Projects:
        def list(self):
            return [{"name": "a"}, {"name": "b"}, {"name": "c"}]

        def evidence_dir(self, name):
            return tmp_path / name / "firmware-evidence"

    for name in ("a", "b"):
        directory = tmp_path / name / "firmware-lab"
        directory.mkdir(parents=True)
        (directory / "ledger.sqlite3").touch()
    visited = []
    def run_one(store, name, origin, image):
        visited.append(name)
        return True
    monkeypatch.setattr(worker, "run_one", run_one)
    assert worker.poll(Projects(), "local", "qemu")
    assert visited == ["a", "b"]
    assert not (tmp_path / "c" / "firmware-lab").exists()
