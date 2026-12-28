import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from esp32_fixtures import initial_pads
from firmware_fakes import FakeBackend, run_one

from tracecad.firmware import execution, qualification, runner, worker
from tracecad.firmware.adapter import lab_events, lab_script
from tracecad.firmware.models import Scenario
from tracecad.firmware.qualification import digest
from tracecad.firmware.service import ledger_for
from tracecad.firmware.stream import Stream


def test_lab_script_orders_records_and_rejects_end_boundary():
    mcu = {"pins": {"4": "a", "5": "b", "18": "c"}}
    scenario = Scenario.model_validate({
        "id": "test", "end_ns": 100, "pulls": {"5": 1},
        "feedback": [{"output": 18, "input": 5, "delay_ns": 2, "inverted": False}],
        "inputs": [{"at_ns": 8, "gpio": 4, "level": 1}],
    })
    assert lab_script(scenario, mcu) == "P 5 1\nF 18 5 2 0\nI 8 4 1\n"
    scenario.inputs[0].at_ns = 100
    with pytest.raises(ValueError):
        lab_script(scenario, mcu)


def test_lab_events_preserve_unknown_levels_and_order():
    assert lab_events("trace-lab 1\nI 0 4 Z\nF 7 18 5 1\n", 100) == [
        {"at_ns": 0, "kind": "input", "gpio": 4, "level": "Z"},
        {"at_ns": 7, "kind": "feedback", "gpio": 5, "level": 1},
    ]


@pytest.mark.parametrize("text", [
    "trace-lab 1\nI 0 4 1",
    "trace-lab 1\nI 100 4 1\n",
    "trace-lab 1\nI 2 4 1\nI 1 4 0\n",
    "trace-lab 1\nI 00 4 1\n",
    "trace-lab 1\nF 0 40 4 1\n",
])
def test_lab_events_reject_incomplete_or_invalid_stream(text):
    with pytest.raises(ValueError):
        lab_events(text, 100)


class RunnerStore:
    revision = "a" * 32

    def __init__(self, root):
        self.root = root
        self.design = {"name": "test", "components": [{
            "ref": "U1", "mpn": "ESP32-MINI-1-N4",
            "pins": {"11": "pull", "13": "script", "15": "output"},
            "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11", "25": "13", "27": "15"},
                    "source": "https://example.com/mcu"},
        }]}

    def inspect(self, name, revision=None):
        return {"revision": revision or self.revision, "design": self.design}

    def evidence_dir(self, name):
        return self.root / "evidence"


def prepared_runner(tmp_path, kind, checks=None, **changes):
    store = RunnerStore(tmp_path)
    ledger = ledger_for(store, "test")
    flash = b"x" * (4 * 1024 * 1024)
    image = hashlib.sha256(flash).hexdigest()
    (ledger.root / "images").mkdir()
    (ledger.root / "images" / image).write_bytes(flash)
    scenario = Scenario.model_validate({
        "id": "functional", "end_ns": 100, "pulls": {"32": 1},
        "inputs": [{"at_ns": 10, "gpio": 25, "level": 1}],
        "checks": checks if checks is not None else [{"kind": "level", "gpio": 27, "level": 1}],
        **changes,
    }).model_dump(mode="json", exclude_none=True)
    ledger.assign(store.revision, "U1", "esp32-mini-1-n4", image)
    ledger.save_scenario(store.revision, "U1", scenario)
    run = ledger.enqueue(store.revision, digest(store.design), "U1", "functional", kind, "local")
    return store, ledger, run


def test_claimed_run_is_locked_before_validation_even_after_lease(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "experiment")
    entered, release = Event(), Event()
    original_inspect = store.inspect

    def inspect(*args):
        entered.set()
        assert release.wait(5)
        return original_inspect(*args)

    monkeypatch.setattr(store, "inspect", inspect)
    monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 1000)
    monkeypatch.setattr(worker, "_project_names", lambda _: iter(["test"]))
    backend = FakeBackend(lambda *args: (_ for _ in ()).throw(ValueError()))
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(run_one, store, "test", "local", backend)
        try:
            assert entered.wait(5)
            monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 2000)
            worker.reconcile(store, [backend])
            assert ledger.get(item["id"])["status"] == "running"
        finally:
            release.set()
        assert task.result(timeout=5)


def test_validation_failure_cleans_already_locked_staging(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "experiment")
    path = ledger.root / ("trace-firmware-" + item["id"])
    staged = []

    def invalid(*args):
        staged.append(path.is_dir())
        raise ValueError("invalid design")

    monkeypatch.setattr(store, "inspect", invalid)
    assert run_one(store, "test", "local", FakeBackend())
    assert staged == [True]
    assert ledger.get(item["id"])["checks"] == [{"status": "error", "detail": "worker validation failed"}]
    assert not path.exists()


def test_runner_rejects_wrong_sized_image(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "experiment")
    monkeypatch.setattr(runner, "read_image", lambda *_: b"x" * (8 * 1024 * 1024))
    assert run_one(store, "test", "local", FakeBackend())
    assert ledger.get(item["id"])["checks"] == [{"status": "error", "detail": "worker validation failed"}]


@pytest.mark.parametrize(("target", "package", "size"), [
    ("esp32-mini-1-n4", "u4wdh", 4),
    ("tinypico", "pico-d4", 4),
    ("esp32-wroom-32e-n8", "d0wd-v3", 8),
    ("esp32-wroom-32ue-n16", "d0wd-v3", 16),
])
def test_runner_uses_target_package(tmp_path, monkeypatch, target, package, size):
    store, ledger, item = prepared_runner(tmp_path, "experiment")
    claim = ledger.claim
    def claim_target(origin, run_id, **options):
        run = claim(origin, run_id, **options)
        run["target"] = target
        return run
    monkeypatch.setattr(runner, "ledger_for", lambda *_: ledger)
    monkeypatch.setattr(ledger, "claim", claim_target)
    monkeypatch.setattr(runner, "inventory", lambda _: [{
        "ref": "U1", "target": target, "issues": [], "pins": {"32": "pull", "25": "script", "27": "output"},
    }])
    monkeypatch.setattr(runner, "read_image", lambda *_: b"x" * (size * 1024 * 1024))
    packages = []
    def efuse(_mac, value):
        packages.append(value)
        raise ValueError("stop after package check")
    monkeypatch.setattr(runner, "efuse", efuse)
    assert run_one(store, "test", "local", FakeBackend())
    assert packages == [package]
    assert ledger.get(item["id"])["status"] == "error"


def test_empty_queue_creates_no_staging_directory(tmp_path):
    store, ledger, item = prepared_runner(tmp_path, "experiment")
    ledger.claim("local")
    ledger.finish(item["id"], "error", [], "")
    assert run_one(store, "test", "local", FakeBackend()) is False
    assert not list(ledger.root.glob("trace-firmware-*"))


def test_cannot_create_stage_finishes_claimed_run_as_staging_error(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "experiment")
    stage = ledger.root / ("trace-firmware-" + item["id"])
    original_mkdir = os.mkdir

    def mkdir(name, *args, **kwargs):
        if name == stage.name:
            raise PermissionError("private")
        return original_mkdir(name, *args, **kwargs)

    monkeypatch.setattr(os, "mkdir", mkdir)
    monkeypatch.setattr(store, "inspect", lambda *args: (_ for _ in ()).throw(ValueError()))
    assert run_one(store, "test", "local", FakeBackend())
    assert ledger.get(item["id"])["checks"] == [{"status": "error", "detail": "worker staging failed"}]
    assert not stage.exists()





def write_clock(root, at_ns):
    """What an emulator with a user's run shows of its chip time."""
    (root.path / execution.CLOCK).write_bytes(at_ns.to_bytes(8, "little"))


def write_trace(root):
    (root.path / "tap.txt").write_text(
        "trace-tap 1\n" + initial_pads(g27="H N") + "R 0 f 1 1\n"
    )
    (root.path / "lab.events").write_text("trace-lab 1\nI 0 32 1\nI 10 25 1\n")
    (root.path / "uart.log").write_bytes(b"")


@pytest.mark.parametrize(("needle", "status"), [("marker", "pass"), ("absent", "fail")])
def test_runner_evaluates_and_retains_serial(tmp_path, caplog, needle, status):
    store, ledger, item = prepared_runner(
        tmp_path, "qualification", [{"kind": "serial", "contains": needle}]
    )

    def execute(root, image, end_ns, pump, *_identity):
        write_trace(root)
        (root.path / "uart.log").write_bytes(b"private marker")
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(item["id"])["status"] == status
    assert ledger.serial(item["id"]) == {"text": "private marker", "bytes": 14, "truncated": False}
    assert "private marker" not in str(ledger.get(item["id"]))
    assert "private marker" not in str(ledger.trace(item["id"]))
    assert "private marker" not in caplog.text


def test_error_run_does_not_retain_serial(tmp_path):
    store, ledger, item = prepared_runner(tmp_path, "qualification")

    def execute(root, image, end_ns, pump, *_identity):
        (root.path / "uart.log").write_bytes(b"private marker")
        raise ValueError("error")

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(item["id"])["status"] == "error"
    assert ledger.serial(item["id"]) == {"text": "", "bytes": 0, "truncated": False}


def test_runner_acknowledges_only_observed_live_commands(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "experiment")

    def execute(root, image, end_ns, pump, *_identity, allowance):
        write_trace(root)
        write_clock(root, 15)
        allowance.accepted()
        assert allowance.tick(None, can_pause=True)
        assert pump() == []
        ledger.inject(item["id"], 32, 1)
        assert pump() == [b"I 32 1\n"]
        with (root.path / "lab.events").open("a") as output:
            output.write("I 20 32 1\n")
        write_clock(root, 30)
        pump()
        return "engine"

    backend = FakeBackend(execute)
    run_one(store, "test", "local", backend)
    assert ledger.get(item["id"])["status"] == "pass"


def test_pull_and_script_do_not_acknowledge_unobserved_live_command(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "experiment")

    def execute(root, image, end_ns, pump, *_identity):
        ledger.inject(item["id"], 32, 1)
        write_trace(root)
        assert pump() == [b"I 32 1\n"]
        return "engine"

    backend = FakeBackend(execute)
    run_one(store, "test", "local", backend)
    assert ledger.get(item["id"])["status"] == "error"


def test_uncommanded_qualification_input_is_rejected(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "qualification")

    def execute(root, image, end_ns, pump, *_identity):
        write_trace(root)
        with (root.path / "lab.events").open("a") as output:
            output.write("I 20 32 1\n")
        pump()
        return "engine"

    backend = FakeBackend(execute)
    run_one(store, "test", "local", backend)
    assert ledger.get(item["id"])["status"] == "error"


def test_uncommanded_experiment_input_is_rejected(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "experiment")

    def execute(root, image, end_ns, pump, *_identity):
        write_trace(root)
        with (root.path / "lab.events").open("a") as output:
            output.write("I 20 32 1\n")
        pump()
        return "engine"

    backend = FakeBackend(execute)
    run_one(store, "test", "local", backend)
    assert ledger.get(item["id"])["status"] == "error"


def test_staging_uses_private_ledger_directory_and_is_cleaned(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "qualification")
    paths = []

    def execute(root, image, end_ns, pump, *_identity):
        paths.append(root.path)
        assert root.path.parent == ledger.root
        assert root.path.stat().st_mode & 0o077 == 0
        write_trace(root)
        pump()
        return "engine"

    backend = FakeBackend(execute)
    run_one(store, "test", "local", backend)
    assert ledger.get(item["id"])["status"] == "pass"
    assert len(paths) == 1 and not paths[0].exists()


def test_staging_is_cleaned_after_execution_error(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "qualification")
    paths = []

    def execute(root, image, end_ns, pump, *_identity):
        paths.append(root.path)
        raise ValueError("execution failed")

    backend = FakeBackend(execute)
    run_one(store, "test", "local", backend)
    assert ledger.get(item["id"])["status"] == "error"
    assert len(paths) == 1 and not paths[0].exists()


@pytest.mark.parametrize(("kind", "start_ns", "serial", "verdicts", "gate"), [
    ("qualification", 1_500_000_000, b"Ready\n", ["pass"] * 5, "pass"),
    ("qualification", 410_000_000, b"Ready\n", ["pass", "unknown", "pass", "pass", "pass"], "blocked"),
    ("qualification", 1_500_000_000, b"abort()\n", ["pass"] * 4 + ["fail"], "blocked"),
    ("experiment", 1_500_000_000, b"Ready\n", ["pass"] * 5, "blocked"),
])
def test_startup_pull_only_affects_dependent_firmware_checks(tmp_path, kind, start_ns, serial, verdicts, gate):
    checks = [{"kind": "quiet", "gpio": gpio} for gpio in (25, 27, 32)]
    checks.extend({"kind": "serial", "excludes": text} for text in ("Guru Meditation", "abort()"))
    store, ledger, item = prepared_runner(
        tmp_path, kind, checks, end_ns=15_000_000_000, observe_from_ns=start_ns, inputs=[], pulls={},
    )

    def execute(root, image, end_ns, pump, *_identity):
        tap = root.path / "tap.txt"
        tap.write_text("trace-tap 1\n" + initial_pads(g25="Z N", g27="Z X", g32="Z N") + "R 0 f 1 1\n")
        (root.path / "lab.events").write_text("trace-lab 1\n")
        (root.path / "uart.log").write_bytes(serial)
        pump()
        with tap.open("a") as output:
            output.write("R 363000000 2 3 3\nP 400000000 25 L N gpio c\n"
                         "P 405000000 32 L N gpio c\nP 422100000 27 L N gpio c\n")
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    result = ledger.get(item["id"])
    assert [check["status"] for check in result["checks"]] == verdicts
    events = ledger.trace(item["id"])["events"]
    assert [(event["at_ns"], event["gpio"]) for event in events if event["kind"] == "unknown"] == [(0, 27)]
    decision = qualification.evaluate(store.design, store.revision, ledger.snapshot(store.revision))
    assert decision["status"] == gate


def test_runner_restart_before_window_downgrades_serial(tmp_path):
    store, ledger, item = prepared_runner(
        tmp_path, "qualification", [{"kind": "serial", "contains": "READY"}], observe_from_ns=50,
    )

    def execute(root, image, end_ns, pump, *_identity):
        write_trace(root)
        with (root.path / "tap.txt").open("a") as output:
            output.write("R 20 1 3 0\n")
        (root.path / "uart.log").write_bytes(b"READY")
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(item["id"])["status"] == "unknown"
    assert ledger.serial(item["id"])["text"] == "READY"


def test_runner_inconclusive_feedback_downgrades_serial(tmp_path):
    store, ledger, item = prepared_runner(
        tmp_path, "qualification", [{"kind": "serial", "contains": "READY"}],
        feedback=[{"output": 27, "input": 32, "delay_ns": 0, "inverted": False}],
    )

    def execute(root, image, end_ns, pump, *_identity):
        write_trace(root)
        with (root.path / "tap.txt").open("a") as output:
            output.write("P 93 27 L N gpio p\n")
        (root.path / "lab.events").write_text("trace-lab 1\nI 0 32 1\nF 0 27 32 1\nI 10 25 1\n")
        (root.path / "uart.log").write_bytes(b"READY")
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(item["id"])["status"] == "unknown"


def test_runner_detects_forbidden_serial_after_last_poll(tmp_path):
    store, ledger, item = prepared_runner(
        tmp_path, "qualification", [{"kind": "serial", "excludes": "ERROR"}],
    )

    def execute(root, image, end_ns, pump, *_identity):
        write_trace(root)
        (root.path / "uart.log").write_bytes(b"ready ")
        pump()
        with (root.path / "uart.log").open("ab") as output:
            output.write(b"ERROR")
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(item["id"])["status"] == "fail"
    assert ledger.serial(item["id"])["text"] == "ready ERROR"


def test_runner_uses_verified_serial_when_file_grows_after_finish(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(
        tmp_path, "qualification", [{"kind": "serial", "excludes": "ERROR"}],
    )
    finish = Stream.finish

    def finish_then_grow(stream):
        result = finish(stream)
        with (stream.folder.path / "uart.log").open("ab") as output:
            output.write(b"ERROR")
        return result

    monkeypatch.setattr(Stream, "finish", finish_then_grow)

    def execute(root, image, end_ns, pump, *_identity):
        write_trace(root)
        (root.path / "uart.log").write_bytes(b"ready")
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(item["id"])["status"] == "pass"
    assert ledger.serial(item["id"]) == {"text": "ready", "bytes": 5, "truncated": False}


@pytest.mark.parametrize(("size", "status"), [(8 * 1024 * 1024, "pass"), (8 * 1024 * 1024 + 1, "error")])
def test_runner_uart_size_limit(tmp_path, size, status):
    store, ledger, item = prepared_runner(
        tmp_path, "qualification", [{"kind": "serial", "contains": "READY"}],
    )

    def execute(root, image, end_ns, pump, *_identity):
        write_trace(root)
        (root.path / "uart.log").write_bytes(b"READY" + b"x" * (size - 5))
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(item["id"])["status"] == status
    serial = ledger.serial(item["id"])
    assert serial["bytes"] == (size if status == "pass" else 0)
    assert serial["truncated"] is (status == "pass")
