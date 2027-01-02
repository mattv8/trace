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


def test_stack_exercises_c6_split_and_raw_with_different_gpio_stimuli():
    from stack.client import SCENARIOS, upload_payload

    qualification = [
        row for row in SCENARIOS
        if row.get("target") == "esp32-c6-mini-1-n4" and row["status"] == "pass"
    ]
    assert {bool(row.get("flash_bytes")) for row in qualification} == {False, True}
    split, = (row for row in qualification if not row.get("flash_bytes"))
    raw, = (row for row in qualification if row.get("flash_bytes"))
    assert split["scenario"]["inputs"] == [
        {"at_ns": 5_000_000_000, "gpio": 2, "level": 1},
        {"at_ns": 7_000_000_000, "gpio": 2, "level": 0},
    ]
    assert raw["scenario"]["inputs"] != split["scenario"]["inputs"]

    files = {"bootloader": b"\xe9boot", "partitions": b"\xaa\x50parts", "firmware": b"\xe9app"}
    route, payload = upload_payload(split, files)
    assert route == "/build"
    assert {key: base64.b64decode(value) for key, value in payload.items()} == {
        "bootloader_b64": files["bootloader"], "partitions_b64": files["partitions"],
        "firmware_b64": files["firmware"],
    }
    route, payload = upload_payload(raw, files)
    assert route == "/register"
    flash = base64.b64decode(payload["flash_b64"])
    assert len(flash) == 4_194_304
    assert flash[:5] == b"\xe9boot"
    assert flash[0x1000] == 0xff
    assert flash[0x8000:0x8007] == b"\xaa\x50parts"
    assert flash[0x10000:0x10004] == b"\xe9app"


def test_c6_stack_cases_infer_gpio_mapping_from_the_project_footprint():
    from stack.client import SCENARIOS, design

    from tracecad.engine import Design
    from tracecad.firmware.inventory import inventory
    from tracecad.firmware.models import Scenario, validate_scenario

    for row in SCENARIOS:
        if row.get("target") != "esp32-c6-mini-1-n4":
            continue
        board = design(row["project"], row["component"])
        component, = board["components"]
        assert component["footprint"] == "Project:c6-module" and "mcu" not in component
        normalized = Design.model_validate(board).model_dump(exclude_none=True)
        mcu, = inventory(normalized)
        assert mcu["target"] == "esp32-c6-mini-1-n4"
        assert mcu["pins"] == {"2": "input", "3": "output"}
        assert mcu["issues"] == []
        validate_scenario(Scenario.model_validate(row["scenario"]), mcu)


def test_stm32_stack_cases_infer_gpio_mapping_and_upload_single_images():
    from stack.client import SCENARIOS, STM32_TARGET, design, upload_payload

    from tracecad.engine import Design
    from tracecad.firmware.inventory import inventory
    from tracecad.firmware.models import Scenario, validate_scenario

    rows = [row for row in SCENARIOS if row.get("target") == STM32_TARGET]
    assert len(rows) == 4
    for row in rows:
        board = design(row["project"], row["component"])
        normalized = Design.model_validate(board).model_dump(exclude_none=True)
        mcu, = inventory(normalized)
        assert mcu["target"] == STM32_TARGET
        assert mcu["pins"] == {"16": "input", "5": "output"}
        assert mcu["issues"] == []
        validate_scenario(Scenario.model_validate(row["scenario"]), mcu)
        route, payload = upload_payload(row, {row["image_file"]: b"image"})
        assert route == "/register"
        assert base64.b64decode(payload["flash_b64"]) == b"image"


def test_stm32_stack_rejects_dead_output_and_missing_reset(monkeypatch):
    from stack import client

    row = next(row for row in client.SCENARIOS if row["project"] == "stm32f4-mirror-elf")
    evidence = {"app_ns": 10, "terminal_ns": row["scenario"]["end_ns"]}
    checks = [{"c6_evidence": evidence}]
    events = [{"kind": "gpio", "gpio": 5, "at_ns": 20, "level": 0}]
    monkeypatch.setattr(client, "trace_events", lambda _path: iter(events))
    monkeypatch.setattr(client, "request", lambda _path: {"text": "STM32F4 APP READY\n"})
    with pytest.raises(RuntimeError, match="one pulse"):
        client.check_stm32_run(row, "/run", checks)
    reset = next(row for row in client.SCENARIOS if row["project"] == "stm32f4-release-reset")
    evidence["terminal_ns"] = reset["scenario"]["end_ns"]
    with pytest.raises(RuntimeError, match="software reset"):
        client.check_stm32_run(reset, "/run", checks)


def test_c6_stack_rejects_pulse_that_does_not_follow_changed_input():
    from stack.client import SCENARIOS, check_c6_mirror

    raw = next(row for row in SCENARIOS if row["project"] == "c6-mirror-raw")
    old_pulse = [(30_000_000, 0), (5_001_000_000, 1), (7_001_000_000, 0)]
    markers = ["C6 APP READY", "C6 GPIO3 HIGH", "C6 GPIO3 LOW"]
    with pytest.raises(RuntimeError, match="did not follow GPIO2"):
        check_c6_mirror(raw["scenario"], old_pulse, [], markers)
    changed_pulse = [(30_000_000, 0), (4_001_000_000, 1), (5_001_000_000, 0)]
    check_c6_mirror(raw["scenario"], changed_pulse, [], markers)


def test_c6_stack_requires_gpio_release_before_software_reset():
    from stack.client import check_c6_reset

    reset_ns = 11_540_000_000
    resets = [{"at_ns": reset_ns, "scope": "digital", "detail": "SW"}]
    markers = ["C6 APP READY", "C6 GPIO3 HIGH", "C6 GPIO3 RELEASED", "C6 SOFTWARE RESET", "C6 APP READY"]
    edges = [(30_000_000, 0), (10_001_000_000, 1), (reset_ns, "Z"), (11_570_000_000, 0)]
    with pytest.raises(RuntimeError, match="release"):
        check_c6_reset(edges, resets, markers)
    edges[2] = (11_040_000_000, "Z")
    check_c6_reset(edges, resets, markers)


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
