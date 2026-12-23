import base64
import fcntl
import hashlib
import logging
import multiprocessing
import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace

import pytest
from esp32_fixtures import initial_pads

from tracecad.firmware import runner, worker
from tracecad.firmware.ledger import Ledger
from tracecad.firmware.service import Lab
from tracecad.store import Store as RealStore


@pytest.fixture(autouse=True)
def project_names_for_test_stores(monkeypatch):
    original = worker._project_names

    def project_names(store):
        if isinstance(store, RealStore):
            return original(store)
        return (project["name"] for project in store.list())

    monkeypatch.setattr(worker, "_project_names", project_names)


def test_run_one_returns_false_when_queue_empty(tmp_path, monkeypatch):
    class EmptyLedger:
        root = tmp_path

        def claim(self, origin):
            assert origin == "local"

    monkeypatch.setattr(runner, "ledger_for", lambda store, name: EmptyLedger())
    assert runner.run_one(object(), "project", "local", "image") is False


class Store:
    revision = "a" * 32

    def __init__(self, root):
        self.root = root
        self.design = {"name": "test", "components": [
            {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "signal"},
             "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"}, "source": "https://example.com/mcu"}}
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
    def execute(root, image, end_ns, pump, *_identity):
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
    store.design["components"][0]["mcu"]["pads"]["27"] = "15"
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
    def execute(root, image, end_ns, pump, *_identity):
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

    def execute(root, image, end_ns, pump, *_identity):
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


def _stage_until_killed(root, run_id, ready):
    with runner.staging(root, run_id) as path:
        (path / "uart.log").write_text("private UART")
        ready.set()
        while True:
            time.sleep(1)


def test_reconcile_killed_owner_preserves_live_staging(tmp_path, monkeypatch):
    class Projects:
        root = tmp_path

        def list(self):
            return [{"name": "a"}, {"name": "b"}]

        def evidence_dir(self, name):
            return tmp_path / name / "firmware-evidence"

    ledgers = [Ledger(tmp_path / name / "firmware-lab") for name in ("a", "b")]
    for ledger in ledgers:
        ledger.assign("a" * 32, "U1", "target", "c" * 64)
        ledger.save_scenario("a" * 32, "U1", {"id": "s"})
    runs = [ledgers[0].enqueue("a" * 32, "b" * 64, "U1", "s", "experiment", "local")
            for _ in range(2)]
    runs.append(ledgers[1].enqueue("a" * 32, "b" * 64, "U1", "s", "experiment", "local"))
    for ledger in (ledgers[0], ledgers[0], ledgers[1]):
        ledger.claim("local")
    children = []
    for ledger, run in zip((ledgers[0], ledgers[0], ledgers[1]), runs, strict=True):
        ready = multiprocessing.Event()
        child = multiprocessing.Process(target=_stage_until_killed, args=(ledger.root, run["id"], ready))
        child.start()
        assert ready.wait(5)
        children.append(child)
    removed = []
    names = ["trace-firmware-" + run["id"] for run in runs]

    def docker(command, **kwargs):
        if command[1] == "ps":
            return subprocess.CompletedProcess(command, 0, stdout="".join(
                f"{name}\t{run['id']}\n" for name, run in zip(names, runs, strict=True)))
        removed.append(command[-1])
        return subprocess.CompletedProcess(command, 0, stdout="")

    monkeypatch.setattr(worker.subprocess, "run", docker)
    try:
        os.kill(children[0].pid, signal.SIGKILL)
        children[0].join(5)
        worker.reconcile(Projects())
        assert removed == [names[0]]
        assert not (ledgers[0].root / names[0]).exists()
        assert ledgers[0].get(runs[0]["id"])["status"] == "error"
        assert all((ledger.root / name / "uart.log").exists()
                   for ledger, name in zip(ledgers, names[1:], strict=True))
    finally:
        for child in children[1:]:
            child.terminate()
            child.join(5)


def test_poll_isolates_project_errors(tmp_path, monkeypatch, caplog):
    class Projects:
        def list(self):
            return [{"name": "a"}, {"name": "b"}]

        def evidence_dir(self, name):
            return tmp_path / name / "firmware-evidence"

    for name in ("a", "b"):
        path = tmp_path / name / "firmware-lab"
        path.mkdir(parents=True)
        (path / "ledger.sqlite3").touch()
    visited = []

    def run_one(store, name, origin, image):
        visited.append(name)
        if name == "a":
            raise ValueError("secret")
        return True

    monkeypatch.setattr(worker, "run_one", run_one)
    caplog.set_level(logging.WARNING, logger="tracecad.firmware.worker")
    assert worker.poll(Projects(), "local", "qemu")
    assert visited == ["a", "b"]
    assert caplog.messages == ["a: ValueError"]


@pytest.mark.parametrize("operation", ["poll", "reconcile"])
def test_unreadable_project_head_does_not_stop_other_projects(tmp_path, monkeypatch, caplog, operation):
    caplog.set_level(logging.WARNING, logger="tracecad.firmware.worker")
    store = RealStore(tmp_path)
    projects = tmp_path / "projects"
    for name in ("a", "b"):
        directory = projects / name
        directory.mkdir(parents=True)
        (directory / "head.json").write_text("{invalid" if name == "a" else '{"revision":"x"}')
        Ledger(directory / "firmware-lab")
    visited = []
    monkeypatch.setattr(worker, "run_one", lambda store, name, origin, image: visited.append(name) or True)
    monkeypatch.setattr(worker.subprocess, "run", lambda cmd, **kw:
                        subprocess.CompletedProcess(cmd, 0, stdout=""))
    if operation == "poll":
        assert worker.poll(store, "local", "qemu")
        assert visited == ["b"]
    else:
        directory = projects / "b" / "firmware-lab" / ("trace-firmware-" + "a" * 32)
        directory.mkdir()
        worker.reconcile(store)
        assert not directory.exists()
    assert "a: JSONDecodeError" in caplog.messages


def test_reconcile_expires_only_unlocked_stale_runs_without_docker(tmp_path, monkeypatch):
    store = RealStore(tmp_path)
    project = tmp_path / "projects" / "test"
    project.mkdir(parents=True)
    (project / "head.json").write_text('{"revision":"x"}')
    ledger = Ledger(project / "firmware-lab")
    ledger.assign("a" * 32, "U1", "target", "c" * 64)
    ledger.save_scenario("a" * 32, "U1", {"id": "s"})
    monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 1000)
    live = ledger.enqueue("a" * 32, "b" * 64, "U1", "s", "experiment", "local")
    dead = ledger.enqueue("a" * 32, "b" * 64, "U1", "s", "experiment", "local")
    ledger.claim("local")
    ledger.claim("local")
    monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 2000)
    assert ledger.claim("hosted") is None
    assert ledger.get(live["id"])["status"] == "running"
    monkeypatch.setattr(worker.subprocess, "run", lambda cmd, **kw:
                        subprocess.CompletedProcess(cmd, 1, stdout=""))
    with runner.staging(ledger.root, live["id"]):
        worker.reconcile(store)
        assert ledger.get(live["id"])["status"] == "running"
        assert ledger.get(dead["id"])["status"] == "error"
        assert ledger.get(dead["id"])["checks"] == [{"status": "error", "detail": "worker lease expired"}]


def test_reconcile_skips_orphans_when_project_cannot_be_inspected(tmp_path, monkeypatch):
    class Projects:
        root = tmp_path

        def list(self):
            return [{"name": "broken"}]

        def evidence_dir(self, name):
            raise OSError("private")

    calls = []

    def docker(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=f"trace-firmware-{'a' * 32}\t{'a' * 32}\n")

    monkeypatch.setattr(worker.subprocess, "run", docker)
    worker.reconcile(Projects())
    assert len(calls) == 1


def test_reconcile_never_removes_unlabelled_container_with_same_name(tmp_path, monkeypatch):
    class Projects:
        root = tmp_path

        def list(self):
            return [{"name": "a"}]

        def evidence_dir(self, name):
            return tmp_path / name / "firmware-evidence"

    ledger = Ledger(tmp_path / "a" / "firmware-lab")
    path = ledger.root / ("trace-firmware-" + "a" * 32)
    path.mkdir()
    calls = []

    def docker(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="")

    monkeypatch.setattr(worker.subprocess, "run", docker)
    worker.reconcile(Projects())
    assert all(command[1] != "rm" for command in calls)


def test_reconcile_docker_failure_and_removal_retry(tmp_path, monkeypatch):
    class Projects:
        root = tmp_path

        def list(self):
            return [{"name": "a"}]

        def evidence_dir(self, name):
            return tmp_path / name / "firmware-evidence"

    ledger = Ledger(tmp_path / "a" / "firmware-lab")
    run_id = "a" * 32
    path = ledger.root / ("trace-firmware-" + run_id)
    path.mkdir()
    (path / "uart.log").write_text("private")
    state = {"list": False, "remove": False}

    def docker(command, **kwargs):
        if command[1] == "ps":
            return subprocess.CompletedProcess(command, 0 if state["list"] else 1,
                                               stdout=f"{path.name}\t{run_id}\n")
        return subprocess.CompletedProcess(command, 0 if state["remove"] else 1, stderr="failed")

    monkeypatch.setattr(worker.subprocess, "run", docker)
    worker.reconcile(Projects())
    assert (path / "uart.log").exists()
    state["list"] = True
    worker.reconcile(Projects())
    assert (path / "uart.log").exists()
    state["remove"] = True
    worker.reconcile(Projects())
    assert not path.exists()


def test_reconcile_keeps_staging_when_abandon_fails(tmp_path, monkeypatch):
    class Projects:
        root = tmp_path

        def list(self):
            return [{"name": "a"}]

        def evidence_dir(self, name):
            return tmp_path / name / "firmware-evidence"

    ledger = Ledger(tmp_path / "a" / "firmware-lab")
    ledger.assign("a" * 32, "U1", "target", "c" * 64)
    ledger.save_scenario("a" * 32, "U1", {"id": "s"})
    run = ledger.enqueue("a" * 32, "b" * 64, "U1", "s", "experiment", "local")
    ledger.claim("local")
    path = ledger.root / ("trace-firmware-" + run["id"])
    path.mkdir()
    (path / "uart.log").write_text("private")
    monkeypatch.setattr(worker.subprocess, "run", lambda cmd, **kw:
                        subprocess.CompletedProcess(cmd, 0, stdout=""))
    original_abandon = Ledger.abandon

    def fail_abandon(self, run_id):
        raise OSError("private")

    monkeypatch.setattr(Ledger, "abandon", fail_abandon)
    worker.reconcile(Projects())
    assert (path / "uart.log").exists()
    assert ledger.get(run["id"])["status"] == "running"
    monkeypatch.setattr(Ledger, "abandon", original_abandon)
    worker.reconcile(Projects())
    assert not path.exists()
    assert ledger.get(run["id"])["status"] == "error"


@pytest.mark.parametrize("failure", ["guard", "directory"])
def test_reconcile_isolates_unopenable_project_staging(tmp_path, monkeypatch, caplog, failure):
    caplog.set_level(logging.WARNING, logger="tracecad.firmware.worker")

    class Projects:
        root = tmp_path

        def list(self):
            return [{"name": "a"}, {"name": "b"}]

        def evidence_dir(self, name):
            return tmp_path / name / "firmware-evidence"

    ledgers = [Ledger(tmp_path / name / "firmware-lab") for name in ("a", "b")]
    paths = []
    runs = []
    for ledger in ledgers:
        ledger.assign("a" * 32, "U1", "target", "c" * 64)
        ledger.save_scenario("a" * 32, "U1", {"id": "s"})
        run = ledger.enqueue("a" * 32, "b" * 64, "U1", "s", "experiment", "local")
        ledger.claim("local")
        path = ledger.root / ("trace-firmware-" + run["id"])
        path.mkdir()
        paths.append(path)
        runs.append(run)
    if failure == "guard":
        (ledgers[0].root / ".staging.lock").mkdir()
    else:
        original_open = os.open

        def deny_directory(path, *args, **kwargs):
            if path == paths[0]:
                raise PermissionError("private")
            return original_open(path, *args, **kwargs)

        monkeypatch.setattr(worker.os, "open", deny_directory)
    monkeypatch.setattr(worker.subprocess, "run", lambda cmd, **kw:
                        subprocess.CompletedProcess(cmd, 0, stdout=""))
    worker.reconcile(Projects())
    assert paths[0].exists()
    assert not paths[1].exists()
    assert ledgers[1].get(runs[1]["id"])["status"] == "error"
    assert caplog.messages == [(
        "a: IsADirectoryError" if failure == "guard" else "a: PermissionError"
    )]


def test_reconcile_removes_only_listed_orphan(tmp_path, monkeypatch):
    class Projects:
        root = tmp_path

        def list(self):
            return []

    calls = []

    def docker(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=f"trace-firmware-{'a' * 32}\t{'a' * 32}\n")

    monkeypatch.setattr(worker.subprocess, "run", docker)
    worker.reconcile(Projects())
    assert calls[0][4] == "label=trace.firmware.store=" + hashlib.sha256(str(tmp_path.resolve()).encode()).hexdigest()
    assert calls[1][-1] == "trace-firmware-" + "a" * 32


def test_reconcile_waits_until_staging_directory_is_locked(tmp_path, monkeypatch):
    class Projects:
        root = tmp_path

        def list(self):
            return [{"name": "a"}]

        def evidence_dir(self, name):
            return tmp_path / name / "firmware-evidence"

    ledger = Ledger(tmp_path / "a" / "firmware-lab")
    run_id = "a" * 32
    path = ledger.root / ("trace-firmware-" + run_id)
    listed, removed = Event(), []

    def docker(command, **kwargs):
        if command[1] == "ps":
            listed.set()
            return subprocess.CompletedProcess(command, 0, stdout=f"{path.name}\t{run_id}\n")
        removed.append(command[-1])
        return subprocess.CompletedProcess(command, 0, stdout="")

    monkeypatch.setattr(worker.subprocess, "run", docker)
    with ThreadPoolExecutor(max_workers=1) as pool, runner.staging_guard(ledger.root):
        path.mkdir()
        reconciliation = pool.submit(worker.reconcile, Projects())
        assert listed.wait(5)
        assert not reconciliation.done()
        descriptor = os.open(path, os.O_RDONLY)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
    try:
        reconciliation.result(timeout=5)
        assert not removed
        assert path.exists()
    finally:
        os.close(descriptor)


def test_sigterm_worker_main_cleans_and_records_run(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "configure_logging", lambda: None)

    class Projects(Store):
        def list(self):
            return [{"name": "test"}]

    store = Projects(tmp_path)
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {"id": "s", "end_ns": 100})
    run = lab.run("test", store.revision, "U1", "s")
    started, removed = tmp_path / "started", tmp_path / "removed"
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        f'  image) echo "sha256:{"a" * 64}" ;;\n'
        "  ps) ;;\n"
        f'  run) touch "{started}"; exec sleep 60 ;;\n'
        f'  rm) touch "{removed}" ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(worker, "Store", lambda root: store)
    monkeypatch.setattr(sys, "argv", ["worker", "--origin", "local", "--image", "trusted:qemu"])
    pid = os.fork()
    if pid == 0:
        try:
            worker.main()
        finally:
            os._exit(0)
    try:
        deadline = time.monotonic() + 10
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert started.exists()
        os.kill(pid, signal.SIGTERM)
        _, status = os.waitpid(pid, 0)
        pid = None
        assert os.WIFEXITED(status)
        assert removed.exists()
        assert lab.status("test", run["id"])["status"] == "error"
        assert not (tmp_path / "firmware-lab" / ("trace-firmware-" + run["id"])).exists()
    finally:
        if pid is not None:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
