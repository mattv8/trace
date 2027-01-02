import hashlib
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise
from threading import Event
from unittest.mock import Mock

import pytest
from esp32_fixtures import initial_pads
from firmware_fakes import FakeBackend, run_one
from test_firmware_arm_image import FLASH, elf, raw

from tracecad.firmware import (
    allowance,
    execution,
    owners,
    qualification,
    runner,
    runs,
    worker,
)
from tracecad.firmware.adapter import lab_events, lab_script
from tracecad.firmware.ledger import Ledger, Reader
from tracecad.firmware.models import Scenario
from tracecad.firmware.qualification import digest
from tracecad.firmware.recorder import Recorder
from tracecad.firmware.service import ledger_for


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


@pytest.mark.parametrize("is_elf", [False, True])
def test_stm32_image_is_flattened_before_staging(tmp_path, monkeypatch, is_elf):
    store, ledger, run = prepared_runner(tmp_path, "qualification")
    image = raw(suffix=b"\x00\xbf\x01")
    uploaded = elf([(1, FLASH, FLASH, image, len(image))]) if is_elf else image
    run["target"] = "stm32f411ceu6"
    run["scenario"] = Scenario.model_validate({
        "id": "functional", "end_ns": 100,
        "inputs": [{"at_ns": 10, "gpio": 45, "level": 1}],
        "checks": [{"kind": "level", "gpio": 5, "level": 1}],
    }).model_dump(mode="json", exclude_none=True)
    run["digest"] = digest(run["scenario"])
    mcu = {"ref": "U1", "issues": [], "target": run["target"], "pins": {"5": "a", "45": "b"}}
    monkeypatch.setattr(runner, "inventory", lambda design: [mcu])
    monkeypatch.setattr(runner, "read_image", lambda root, image: uploaded)
    item = runner._Run(store, "test", ledger, run)

    class Backend(FakeBackend):
        def ready(self, *, profile):
            return profile == "renode-stm32f4"

    item.prepare(Backend())

    class Folder:
        def __init__(self):
            self.files = {}

        def create(self, name, data):
            self.files[name] = data

    folder = Folder()
    item.fill(folder)
    assert folder.files["flash.bin"] == image + b"\xff"
    assert folder.files["efuse.bin"] == b""
    assert item.profile_options == {"profile": "renode-stm32f4"}
    assert not hasattr(item, "flash")


def test_network_experiment_stages_classic_flash_before_peer_execution(tmp_path, monkeypatch):
    store, ledger, run = prepared_runner(tmp_path, "experiment")
    run["origin"] = "hosted"
    run["scenario"] = {"id": "network", "end_ns": 100, "network": {
        "hostname": "device.test", "path": "/client", "message": "on", "gpio": 27, "level": 1,
    }}
    run["digest"] = digest(run["scenario"])
    flash = b"network flash"
    monkeypatch.setattr(runner, "read_image", lambda *_: flash)
    monkeypatch.setattr(runner, "inventory", lambda _: [{"ref": "U1", "pins": {"27": "output"}}])
    item = runner._UsersRun(store, "test", ledger, run)
    item.upkeep = Mock()
    marker = Mock()
    marker.create = Mock()

    class ReachedPeer(Exception):
        pass

    class Backend(FakeBackend):
        def execute(self, run_id, stage, end_ns, pump, *, peer):
            assert peer == {"hostname": "device.test", "path": "/client", "message": "on"}
            marker.create.assert_any_call("flash.bin", flash)
            raise ReachedPeer

    with pytest.raises(ReachedPeer):
        item._experiment(Backend(), marker, Mock())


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


@pytest.mark.parametrize("kind", ["qualification", "experiment"])
@pytest.mark.parametrize("size", [0, 65_536 - 14, 65_536])
def test_error_run_retains_the_beginning_of_its_serial(tmp_path, caplog, kind, size):
    store, ledger, item = prepared_runner(tmp_path, kind)
    printed = b"private marker" + b"x" * size

    def execute(root, image, end_ns, pump, *_identity):
        (root.path / "uart.log").write_bytes(printed)
        raise ValueError("private marker")

    assert run_one(store, "test", "local", FakeBackend(execute))
    result = ledger.get(item["id"])
    assert (result["status"], result["checks"]) == ("error", [{"status": "error", "detail": "worker execution failed"}])
    assert ledger.serial(item["id"]) == {"text": printed[:65_536].decode(), "bytes": len(printed), "truncated": size == 65_536}
    followed = Reader(ledger.root).followed(item["id"])
    assert followed["work"]["reason"] is None
    for shown in (result, followed, ledger.trace(item["id"]), caplog.text):
        assert "private marker" not in str(shown)


def test_serial_after_a_lost_piece_is_not_joined_to_the_beginning(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "qualification")

    def execute(root, image, end_ns, pump, *_identity):
        uart = root.path / "uart.log"
        uart.write_bytes(b"one ")
        pump()
        uart.write_bytes(b"one two ")
        with monkeypatch.context() as patch:
            patch.setattr(Ledger, "record", lambda *_args, **_options: (_ for _ in ()).throw(sqlite3.OperationalError("private")))
            with pytest.raises(sqlite3.OperationalError):
                pump()
        uart.write_bytes(b"one two three")
        raise ValueError("private")

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.serial(item["id"]) == {"text": "one ", "bytes": 13, "truncated": True}
    assert ledger.serial(item["id"], 0) == {"data": "b25lIA==", "next": 4, "more": False, "bytes": 13}


def test_c6_experiment_observes_only_scripted_inputs(tmp_path):
    run = {"id": "test", "target": "esp32-c6-mini-1-n4", "kind": "experiment"}
    scenario = Scenario.model_validate({"id": "test", "end_ns": 100, "pulls": {"2": 0},
                                        "inputs": [{"at_ns": 32, "gpio": 2, "level": 1}]})
    inputs = runner._Inputs(Ledger(tmp_path), run, scenario)
    inputs.check([{"at_ns": 0, "kind": "input", "gpio": 2, "level": 0},
                  {"at_ns": 32, "kind": "input", "gpio": 2, "level": 1}])
    with pytest.raises(ValueError, match="unexpected input"):
        inputs.check([{"at_ns": 48, "kind": "input", "gpio": 3, "level": 1}])


def test_c6_experiment_pumps_progress_without_fetching_commands(tmp_path):
    from test_firmware_worker import c6_project

    store, lab = c6_project(tmp_path, "local")
    lab.scenario("test", store.revision, "U1", {
        "id": "scripted", "end_ns": 100, "inputs": [{"at_ns": 48, "gpio": 2, "level": 1}],
        "checks": [{"kind": "serial", "contains": "A"}],
    })
    run = lab.run("test", store.revision, "U1", "scripted", "experiment")

    class Backend(FakeBackend):
        def ready(self, *, profile):
            return profile == "qemu-esp32c6"

    def execute(root, image, end_ns, pump, *_identity, allowance):
        assert (root.path / "lab.script").read_text() == "I 48 2 1\n"
        allowance.accepted()
        assert allowance.tick(None, can_pause=True)
        tap = "trace-tap 1\n" + "".join(f"P 0 {gpio} Z N gpio c\n" for gpio in range(31)) + "R 0 f 1 1\n"
        (root.path / "tap.txt").write_text(tap)
        (root.path / "lab.events").write_text(f"trace-lab 1\nB 10\nT 20 65\nI 48 2 1\nE 100 {len(tap)} 1\n")
        (root.path / "uart.log").write_bytes(b"A")
        write_clock(root, 100)
        assert pump() == []
        return "engine"

    assert run_one(store, "test", "local", Backend(execute))
    assert lab.status("test", run["id"])["status"] == "pass"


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
    finish, grown = Recorder.finish, []

    def finish_then_grow(recorder, partial):
        yield from finish(recorder, partial)
        with (recorder.stage.path / "uart.log").open("ab") as output:
            grown.append(output.write(b"ERROR"))

    monkeypatch.setattr(Recorder, "finish", finish_then_grow)

    def execute(root, image, end_ns, pump, *_identity):
        write_trace(root)
        (root.path / "uart.log").write_bytes(b"ready")
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(item["id"])["status"] == "pass"
    assert ledger.serial(item["id"]) == {"text": "ready", "bytes": 5, "truncated": False}
    assert grown == [5]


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
    assert (serial["bytes"], serial["truncated"]) == (size, True)
    assert serial["text"] == "READY" + "x" * (65_536 - 5)
    page = ledger.serial(item["id"], 65_530)
    assert (page["next"], page["more"], page["bytes"]) == (65_536, False, size)
    reason = Reader(ledger.root).followed(item["id"])["work"]["reason"]
    assert reason == (None if status == "pass" else "Serial output exceeded the 8 MiB qualification limit.")


def test_a_qualification_finds_serial_text_behind_what_it_stores(tmp_path):
    store, ledger, item = prepared_runner(tmp_path, "qualification", [{"kind": "serial", "excludes": "ERROR"}])

    def execute(root, image, end_ns, pump, *_identity):
        write_trace(root)
        (root.path / "uart.log").write_bytes(b"x" * 3_000_000 + b"ERROR")
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(item["id"])["status"] == "fail"
    assert ledger.serial(item["id"])["bytes"] == 3_000_005
    with ledger._read() as db:
        assert db.execute("SELECT sum(length(content)) FROM serial_parts").fetchone()[0] == 65_536
    assert reason_shown(store, ledger, item["id"]) is None


def reason_shown(store, ledger, run_id):
    row = runs.row_of(Reader(ledger.root).followed(run_id))
    reason = runs.described(row, mine=True)["reason"]
    return reason and reason["text"]


def test_a_long_qualification_with_inputs_is_recorded_in_the_order_of_time(tmp_path):
    edges, step = 12_000, 1000
    end_ns = (edges + 10) * step
    inputs = [{"at_ns": number * 90 * step, "gpio": 25, "level": number % 2} for number in range(1, 129)]
    analog = [{"at_ns": number * 91 * step, "gpio": 34, "mv": number} for number in range(1, 129)]
    checks = [{"kind": "level", "gpio": 27, "level": 1}, {"kind": "serial", "contains": "READY"}]
    store, ledger, _ = prepared_runner(tmp_path, "qualification", checks)
    component = store.design["components"][0]
    component["pins"]["9"] = "sense"
    component["mcu"]["pads"]["34"] = "9"
    scenario = Scenario.model_validate({"id": "long", "end_ns": end_ns, "pulls": {"32": 1}, "inputs": inputs, "analog": analog,
                                        "checks": checks, "observe_from_ns": edges * step + 1}).model_dump(mode="json", exclude_none=True)
    ledger.save_scenario(store.revision, "U1", scenario)
    first = ledger.claim("local")
    ledger.finish(first["id"], "error", [], "")
    run_id = ledger.enqueue(store.revision, digest(store.design), "U1", "long", "qualification", "local")["id"]
    tap = [(number * step, f"P {number * step} 27 {'LH'[number % 2 == 0]} N gpio p\n") for number in range(1, edges + 1)]
    lab = sorted([(item["at_ns"], f"I {item['at_ns']} 25 {item['level']}\n") for item in inputs]
                 + [(item["at_ns"], f"A {item['at_ns']} 34 {item['mv']}\n") for item in analog])

    def execute(root, image, end, pump, *_identity):
        assert root.end_ns == end == end_ns
        write_trace(root)
        (root.path / "lab.events").write_text("trace-lab 1\nI 0 32 1\n")
        for start in range(0, end_ns, end_ns // 7):
            until = start + end_ns // 7
            for name, lines in (("tap.txt", tap), ("lab.events", lab)):
                with (root.path / name).open("a") as output:
                    output.writelines(line for at_ns, line in lines if start <= at_ns < until)
            with (root.path / "uart.log").open("ab") as output:
                output.write(b"READY\n")
            write_clock(root, min(until, end_ns))
            assert pump() == []
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    result = ledger.get(run_id)
    assert (result["status"], [check["status"] for check in result["checks"]]) == ("pass", ["pass", "pass"])
    events, page = [], {"next": 0, "more": True}
    while page["more"]:
        page = ledger.trace(run_id, page["next"])
        events += page["events"]
    kinds = [event["kind"] for event in events]
    assert kinds.count("gpio") > edges and kinds.count("input") == 129 and kinds.count("analog") == 128 and "uart" in kinds
    assert all(earlier["at_ns"] <= later["at_ns"] for earlier, later in pairwise(events))
    middle = ledger.seek(run_id, from_ns=end_ns // 2, limit=5)
    assert middle["events"] == [event for event in events if event["at_ns"] >= end_ns // 2][:5]
    assert {event["kind"] for event in middle["state"]} == {"gpio", "input", "analog"}
    assert ledger.marks(run_id, 0, end_ns)["events"] == len(events)


@pytest.mark.parametrize(("bound", "most", "reason"), [
    ("QUALIFICATION_MAX_EVENTS", 5, "Recorded trace exceeded the qualification event limit."),
    ("QUALIFICATION_MAX_TRACE_BYTES", 300, "Recorded trace exceeded the qualification size limit."),
])
def test_a_qualification_over_its_size_says_so_and_keeps_its_serial(tmp_path, monkeypatch, bound, most, reason):
    monkeypatch.setattr(runner, bound, most)
    store, ledger, item = prepared_runner(tmp_path, "qualification")

    def execute(root, image, end_ns, pump, *_identity):
        write_trace(root)
        write_clock(root, 15)
        pump()
        with (root.path / "tap.txt").open("a") as output:
            output.write("P 20 27 L N gpio p\n" * 10)
        (root.path / "uart.log").write_bytes(b"private marker")
        write_clock(root, 30)
        try:
            pump()
        except ValueError as error:
            raise ValueError("control pump failed") from error

    assert run_one(store, "test", "local", FakeBackend(execute))
    result = ledger.get(item["id"])
    assert result["checks"] == [{"status": "error", "detail": "worker execution failed"}]
    assert reason_shown(store, ledger, item["id"]) == f"The emulator stopped with an error. {reason}"
    assert ledger.serial(item["id"]) == {"text": "private marker", "bytes": 14, "truncated": False}
    assert 0 < len(ledger.trace(item["id"])["events"]) <= 5


def test_a_bad_uart_echo_is_named_and_its_serial_is_kept(tmp_path):
    store, ledger, item = prepared_runner(tmp_path, "experiment", [], end_ns=1_000_000, inputs=[],
                                          uart=[{"at_ns": 0, "uart": 0, "baud": 115200, "hex": "700a"}])

    def execute(root, image, end_ns, pump, *_identity):
        write_trace(root)
        (root.path / "lab.events").write_text("trace-lab 1\nI 0 32 1\nU 86806 113\n")
        (root.path / "uart.log").write_bytes(b"private marker")
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(item["id"])["checks"] == [{"status": "error", "detail": "worker stream failed"}]
    assert reason_shown(store, ledger, item["id"]) == "The emulator stopped with an error. Invalid UART input echo."
    assert ledger.serial(item["id"])["text"] == "private marker"


@pytest.mark.parametrize(("error", "reason"), [
    (execution.OldImage(), "This emulator image is older than Trace. Build it again."),
    (ValueError("line 12: invalid token"), "Invalid emulator trace."),
    (ValueError("QEMU exited unsuccessfully"), "QEMU exited with an error."),
    (ValueError("QEMU output limit exceeded"), "An output file of QEMU exceeded its size limit."),
    (ValueError("invalid token private"), None),
    (RuntimeError("QEMU exited unsuccessfully"), None),
])
def test_only_known_words_explain_a_failure(tmp_path, error, reason):
    store, ledger, item = prepared_runner(tmp_path, "qualification")

    def execute(*_args):
        raise error

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert Reader(ledger.root).followed(item["id"])["work"]["reason"] == reason


@pytest.mark.parametrize("ending", ["STORAGE", "DISK"])
def test_a_qualification_ends_when_there_is_no_room_for_its_record(tmp_path, monkeypatch, ending):
    monkeypatch.setattr(allowance, "EXCHANGE_SECONDS", 0.02)
    monkeypatch.setattr(allowance, "STORAGE_SECONDS", 0.02)
    store, ledger, item = prepared_runner(tmp_path, "qualification")
    if ending == "STORAGE":
        monkeypatch.setattr(allowance, "FIRMWARE_BUDGET_BYTES", 1)
        owners.write(tmp_path, "owner", ["test"])
    else:
        monkeypatch.setattr(allowance, "SMALL_RECORD_BYTES", 1)
        monkeypatch.setattr(allowance, "DISK_RESERVE_BYTES", 1 << 62)

    def execute(root, image, end_ns, pump, *_identity):
        write_trace(root)
        write_clock(root, 50)
        until = time.monotonic() + 10
        while pump() is not execution.STOP:
            assert time.monotonic() < until
            time.sleep(0.005)
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    result = ledger.get(item["id"])
    assert (result["status"], result["checks"]) == ("error", [{"status": "error", "detail": "stopped before the run ended"}])
    assert Reader(ledger.root).followed(item["id"])["work"]["ending"] == ending
