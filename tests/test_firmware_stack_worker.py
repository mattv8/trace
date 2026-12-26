"""The firmware worker on the emulator service: killed processes, SIGTERM, and the KiCad child loop."""

import base64
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from firmware_fakes import run_one
from firmware_stub import ROOT, alive, start_service, wait_for_pid
from test_firmware_worker import Store as RecordStore

from tracecad import cli
from tracecad.firmware import execution, worker
from tracecad.firmware.emulator_service import SOCKET
from tracecad.firmware.service import Lab
from tracecad.store import Store


class Projects(RecordStore):
    def list(self):
        return [{"name": "test"}]


@pytest.fixture
def volume():
    path = Path(tempfile.mkdtemp(prefix="es-"))
    path.chmod(0o700)
    yield path
    shutil.rmtree(path, ignore_errors=True)
    shutil.rmtree(path.with_name(path.name + "-store"), ignore_errors=True)


@pytest.fixture
def stub(tmp_path):
    from firmware_stub import STUB

    pidfile = tmp_path / "pid"

    def make(mode):
        path = tmp_path / f"qemu-{mode}"
        path.write_text(STUB.format(python=sys.executable, mode=mode, pidfile=str(pidfile)))
        path.chmod(0o755)
        return path

    make.pidfile = pidfile
    return make


@pytest.fixture
def queued_run(tmp_path, monkeypatch):
    store = Projects(tmp_path)
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {"id": "s", "end_ns": 100})
    run = lab.run("test", store.revision, "U1", "s")
    monkeypatch.setattr(worker, "_project_names", lambda _store: ["test"])
    return store, lab, run


def place_of(volume):
    return execution.places([volume])[0]


def fork_worker(store, monkeypatch, binary, volume):
    monkeypatch.setenv("TRACE_EMULATOR_DIR", str(volume))
    monkeypatch.setattr(worker, "BINARY", str(binary))
    monkeypatch.setattr(worker, "Store", lambda root: store)
    monkeypatch.setattr(sys, "argv", ["worker", "--origin", "local", "--backend", "service"])
    pid = os.fork()
    if pid == 0:
        try:
            worker.main()
        finally:
            os._exit(0)
    return pid


def test_sigterm_during_a_service_run_ends_it_as_an_error(queued_run, monkeypatch, volume, stub, tmp_path):
    store, lab, run = queued_run
    binary = stub("hang")
    service = start_service(volume, binary)
    pid = fork_worker(store, monkeypatch, binary, volume)
    try:
        qemu = wait_for_pid(stub)
        started = time.monotonic()
        os.kill(pid, signal.SIGTERM)
        _, status = os.waitpid(pid, 0)
        pid = None
        assert os.WIFEXITED(status)
        assert time.monotonic() - started < 10
        assert lab.status("test", run["id"])["status"] == "error"
        assert service.wait(timeout=10) == 0
        assert not alive(qemu)
        assert sorted(os.listdir(volume)) == [SOCKET]
        assert not (tmp_path / "firmware-lab" / ("trace-firmware-" + run["id"])).exists()
    finally:
        if pid is not None:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        if service.poll() is None:
            service.kill()


def test_sigkilled_worker_is_recovered_by_the_next_reconciliation(queued_run, monkeypatch, volume, stub, tmp_path):
    store, lab, run = queued_run
    binary = stub("hang")
    service = start_service(volume, binary)
    pid = fork_worker(store, monkeypatch, binary, volume)
    try:
        qemu = wait_for_pid(stub)
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        pid = None
        assert service.wait(timeout=10) == 0
        deadline = time.monotonic() + 5
        while alive(qemu) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not alive(qemu)
        assert lab.status("test", run["id"])["status"] == "running"
        worker.reconcile(store, [execution.ServiceBackend(place_of(volume), binary, tmp_path)])
        assert lab.status("test", run["id"])["status"] == "error"
        assert not (tmp_path / "firmware-lab" / ("trace-firmware-" + run["id"])).exists()
        assert not (volume / run["id"]).exists()
    finally:
        if pid is not None:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        if service.poll() is None:
            service.kill()


@pytest.mark.skipif(sys.platform != "linux", reason="parent-death signal is Linux only")
def test_killed_service_fails_the_run_in_the_worker(queued_run, volume, stub, tmp_path):
    store, lab, run = queued_run
    binary = stub("hang")
    service = start_service(volume, binary)
    backend = execution.ServiceBackend(place_of(volume), binary, volume.with_name(volume.name + "-store"))
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(run_one, store, "test", "local", backend)
            wait_for_pid(stub)
            service.kill()
            service.wait(timeout=10)
            assert future.result(timeout=30) is True
    finally:
        if service.poll() is None:
            service.kill()
    assert lab.status("test", run["id"])["status"] == "error"
    assert not (tmp_path / "firmware-lab" / ("trace-firmware-" + run["id"])).exists()
    assert sorted(os.listdir(volume)) == [SOCKET]


def test_kicad_work_goes_on_while_the_firmware_child_crashes_in_a_loop(monkeypatch, tmp_path):
    monkeypatch.setenv("TRACE_EMULATOR_DIR", str(tmp_path))
    monkeypatch.setattr(cli.FirmwareChild, "command", (sys.executable, "-c", "import sys; sys.exit(3)"))
    monkeypatch.setattr(cli.FirmwareChild, "first_delay", 0.01)
    monkeypatch.setattr(cli.FirmwareChild, "max_delay", 0.02)
    starts, passes = [], []
    original_popen = cli.subprocess.Popen

    def counting_popen(*args, **kwargs):
        starts.append(1)
        return original_popen(*args, **kwargs)

    class Jobs:
        def __init__(self, store):
            pass

        def work(self, tick=None):
            for _ in range(60):
                tick()
                passes.append(1)
                time.sleep(0.02)

    monkeypatch.setattr(cli, "Jobs", Jobs)
    monkeypatch.setattr(cli.subprocess, "Popen", counting_popen)
    cli.run_worker(Store(tmp_path / "home"))
    assert len(passes) == 60
    assert len(starts) >= 3


def test_sigterm_to_tracecad_worker_ends_within_ten_seconds_and_stops_the_child(tmp_path, volume):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "TRACE_HOME": str(tmp_path / "home"),
           "TRACE_EMULATOR_DIR": str(volume)}
    code = "import sys; sys.argv = ['tracecad', 'worker']; from tracecad.cli import main; main()"
    parent = subprocess.Popen([sys.executable, "-c", code], env=env)
    try:
        child = None
        deadline = time.monotonic() + 10
        while child is None and time.monotonic() < deadline:
            listing = subprocess.run(["pgrep", "-P", str(parent.pid)], capture_output=True, text=True,
                                     check=False).stdout.split()
            child = int(listing[0]) if listing else None
            time.sleep(0.05)
        assert child is not None
        started = time.monotonic()
        parent.send_signal(signal.SIGTERM)
        assert parent.wait(timeout=10) is not None
        assert time.monotonic() - started < 10
        deadline = time.monotonic() + 5
        while alive(child) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not alive(child)
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=10)
