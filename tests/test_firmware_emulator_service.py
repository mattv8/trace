"""The emulator service and the worker's service back end, with real processes and a stand-in QEMU."""

import errno
import hashlib
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from firmware_fakes import (
    cleanup_folders,  # noqa: F401 - pytest discovers the autouse fixture
    folder,
)
from firmware_stub import ROOT, STUB, alive, start_service, wait_for_pid

from tracecad.firmware import emulator_service as protocol
from tracecad.firmware import execution
from tracecad.sim.allowance import Ended

RUN = "a" * 32
PARTS_TABLE = {"schema": protocol.SCHEMA, "run": RUN, "emulator": "qemu-esp32", "chip": "esp32"}


def renode_install(root):
    files = {
        "renode": b"#!/bin/sh\nexit 0\n",
        "librenode_noexec.so": b"shim",
        "tlib/Antmicro.Renode.translate-arm-m-le.so": b"tlib",
        "bundle/Renode.dll": b"bundle",
        "bundle/Antmicro.Renode.Peripherals.dll": b"peripherals",
    }
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (root / "renode").chmod(0o755)
    manifest = {name: hashlib.sha256(content).hexdigest() for name, content in files.items()
                if not name.startswith("bundle/")}
    bundle = sorted((name, content) for name, content in files.items() if name.startswith("bundle/"))
    data = "".join(f"{name} {hashlib.sha256(content).hexdigest()}\n" for name, content in bundle)
    manifest.update(bundle_files=len(bundle), bundle_sha256=hashlib.sha256(data.encode()).hexdigest())
    (root / "renode-runtime.json").write_text(json.dumps(manifest))


@pytest.fixture
def renode_seat(tmp_path):
    renode_install(tmp_path)
    service = protocol.SeatService(tmp_path, tmp_path, tmp_path / "renode", renode_root=tmp_path)
    yield service
    os.close(service._root)


def test_renode_identity_and_readiness(tmp_path, renode_seat):
    digest = protocol.renode_digest(tmp_path)
    service = renode_seat
    assert {"emulator": protocol.RENODE_STM32F4, "chip": "stm32f4", "sha256": digest} in service.ready_answer()["supports"]
    request = {**PARTS_TABLE, "emulator": protocol.RENODE_STM32F4, "chip": "stm32f4",
               "params": {"end_ns": 100, "sha256": "0" * 64}}
    caller, listener = socket.socketpair()
    with caller, listener:
        caller.sendall(protocol.encode(request))
        assert not service._handle(listener)
        assert protocol.decode(protocol.read_line(caller, 1)) == {"refused": "version"}
    (tmp_path / "renode-runtime.json").write_text("{}")
    with pytest.raises(ValueError):
        protocol.renode_digest(tmp_path)


def test_renode_is_refused_without_confinement(tmp_path):
    renode_install(tmp_path)
    service = protocol.Service(tmp_path, tmp_path / "missing", renode_root=tmp_path)
    assert all(row["emulator"] != protocol.RENODE_STM32F4 for row in service.ready_answer()["supports"])
    request = {**PARTS_TABLE, "emulator": protocol.RENODE_STM32F4, "chip": "stm32f4",
               "params": {"end_ns": 100, "sha256": protocol.renode_digest(tmp_path)}}
    caller, listener = socket.socketpair()
    with caller, listener:
        caller.sendall(protocol.encode(request))
        assert not service._handle(listener)
        assert protocol.decode(protocol.read_line(caller, 1)) == {"refused": "unavailable"}
    with pytest.raises(protocol.Refused, match="unavailable"):
        service._start(protocol._request(request))
    seat = protocol.SeatService(tmp_path, tmp_path, tmp_path / "missing", renode_root=tmp_path)
    try:
        assert any(row["emulator"] == protocol.RENODE_STM32F4 for row in seat.ready_answer()["supports"])
    finally:
        os.close(seat._root)


@pytest.mark.parametrize("damage", ["tlib", "binary", "bundle", "modified_dll", "deleted_dll", "symlink"])
def test_renode_damaged_installation_is_unavailable(tmp_path, renode_seat, damage):
    assert protocol.renode_digest(tmp_path)
    if damage == "tlib":
        (tmp_path / "tlib/Antmicro.Renode.translate-arm-m-le.so").unlink()
    elif damage == "binary":
        (tmp_path / "renode").write_bytes(b"modified")
    elif damage == "bundle":
        shutil.rmtree(tmp_path / "bundle")
    elif damage == "modified_dll":
        (tmp_path / "bundle/Renode.dll").write_bytes(b"modified")
    elif damage == "deleted_dll":
        (tmp_path / "bundle/Renode.dll").unlink()
    else:
        (tmp_path / "bundle/link").symlink_to(tmp_path / "renode")
    with pytest.raises((ValueError, OSError)):
        protocol.renode_digest(tmp_path)
    with pytest.raises(protocol.Refused, match="unavailable"):
        renode_seat._identity(protocol.RENODE_STM32F4)
    assert all(row["emulator"] != protocol.RENODE_STM32F4 for row in renode_seat.ready_answer()["supports"])


def test_renode_child_limits(monkeypatch):
    limits = []
    monkeypatch.setattr(protocol, "_largest_file", lambda: 128 * 1024 * 1024)
    monkeypatch.setattr(protocol.resource, "setrlimit", lambda kind, value: limits.append((kind, value)))
    monkeypatch.setattr(protocol, "_prctl", lambda *_args: None)
    protocol._renode_child_limits()
    assert limits == [(protocol.resource.RLIMIT_FSIZE, (64 * 1024 * 1024,) * 2)]
    service = protocol.Service.__new__(protocol.Service)
    service._prepare_child(True, protocol.RENODE_STM32F4)()
    assert limits[-1] == (protocol.resource.RLIMIT_FSIZE, (64 * 1024 * 1024,) * 2)
    assert protocol.MAX_OUTPUT == 16 * 1024 * 1024


def test_seat_backend_renode_readiness_and_allowance_limit(tmp_path, monkeypatch):
    scratch = ROOT / ".sessions" / "renode-stm32-stage1"
    scratch.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(scratch)
    with tempfile.TemporaryDirectory(dir=".") as short:
        shared = Path(Path(short).name) / "shared"
        shared.mkdir()
        files = tmp_path / "files"
        files.mkdir()
        renode_install(tmp_path)
        binary = tmp_path / "renode"
        binary.write_text(
            f"#!{sys.executable}\n"
            "import os,time\n"
            "open(os.path.join(os.environ['TRACE_RUN_ROOT'], 'uart.log'), 'wb').truncate(16777217)\n"
            "time.sleep(10)\n"
        )
        manifest_path = tmp_path / "renode-runtime.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["renode"] = hashlib.sha256(binary.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest))
        marker = tmp_path / "confined"
        monkeypatch.setattr(protocol.seats, "_check_room", lambda _: None)
        monkeypatch.setattr(protocol.confine, "confine", lambda: marker.write_text("called"))
        reception = protocol.seats.Reception(shared, 1)
        reception.open()
        service = protocol.SeatService(shared, files, binary, renode_root=tmp_path)
        backend = execution.SeatBackend(
            execution.Place("test", shared, frozenset(), shared / protocol.seats.seat_socket(1)),
            binary, tmp_path, renode_root=tmp_path,
        )
        thread = None
        try:
            service.open()
            thread = threading.Thread(target=service.serve, daemon=True)
            thread.start()
            assert backend.ready(profile=protocol.RENODE_STM32F4)
            request = {**PARTS_TABLE, "emulator": protocol.RENODE_STM32F4, "chip": "stm32f4",
                       "params": {"end_ns": 100, "sha256": "0" * 64}}
            with backend._connect(5) as connection:
                connection.sendall(protocol.encode(request))
                assert protocol.decode(protocol.read_line(connection, 5)) == {"refused": "version"}
            with backend.stage(RUN, None) as staged:
                for name in execution.INPUTS:
                    staged.create(name, b"")
                with pytest.raises(Ended) as ended:
                    backend.execute(RUN, staged, 100, list, allowance=Allowance(), profile=protocol.RENODE_STM32F4)
                assert ended.value.code == "OUTPUT"
            thread.join(timeout=10)
            assert not thread.is_alive()
            assert marker.read_text() == "called"
        finally:
            backend.close()
            if service._claim is not None:
                service._claim.give_back()
            reception.close()
            os.close(service._root)


def test_renode_request_validation():
    message = {**PARTS_TABLE, "emulator": protocol.RENODE_STM32F4, "chip": "stm32f4",
               "params": {"end_ns": 100, "sha256": "a" * 64}}
    assert protocol._request(message).part.profile == protocol.RENODE_STM32F4
    for extra in ({"realtime": True}, {"peer": None}, {"sha256": "bad"}):
        with pytest.raises(protocol.ProtocolError):
            protocol._request({**message, "params": {**message["params"], **extra}})


def test_renode_launch_environment(tmp_path, monkeypatch, renode_seat):
    binary = tmp_path / "renode"
    binary.write_text("#!/bin/sh\nexit 0\n")
    service = renode_seat
    captured = {}

    def popen(command, **kwargs):
        captured.update(command=command, **kwargs)
        return object()

    monkeypatch.setattr(protocol.subprocess, "Popen", popen)
    calls = []
    monkeypatch.setattr(protocol, "_renode_child_limits", lambda: calls.append("limits"))
    monkeypatch.setattr(protocol.confine, "confine", lambda: calls.append("confine"))
    request = protocol._request({**PARTS_TABLE, "emulator": protocol.RENODE_STM32F4, "chip": "stm32f4",
                                 "params": {"end_ns": 100, "sha256": "a" * 64}})
    _, stderr = service._start(request)
    stderr.close()
    assert captured["command"][:4] == [str(binary), "--disable-xwt", "--console", "-e"]
    assert captured["stdin"] == subprocess.PIPE
    assert captured["env"]["LD_PRELOAD"] == str(tmp_path / "librenode_noexec.so")
    assert captured["env"]["DOTNET_EnableWriteXorExecute"] == "0"
    assert captured["env"]["TRACE_RUN_ROOT"] == str(tmp_path / RUN)
    assert captured["env"]["TRACE_END_NS"] == "100"
    captured["preexec_fn"]()
    assert calls == ["limits", "confine"]


def test_renode_completion_requires_exact_end_marker(renode_seat):
    service = renode_seat
    request = protocol._request({**PARTS_TABLE, "emulator": protocol.RENODE_STM32F4, "chip": "stm32f4",
                                 "params": {"end_ns": 100, "sha256": "a" * 64}})
    folder = Mock()
    folder.regular.return_value = True
    folder.stat.return_value = None
    with tempfile.TemporaryFile() as stderr:
        stderr.write(b"trace-end-ns reached 99\n")
        assert service._finished(SimpleNamespace(returncode=0), folder, stderr, request, execution) == "exited"
        stderr.seek(0)
        stderr.truncate()
        stderr.write(b"trace-end-ns reached 100\n")
        assert service._finished(SimpleNamespace(returncode=0), folder, stderr, request, execution) == "complete"
        folder.stat.return_value = SimpleNamespace(st_mode=stat.S_IFREG, st_size=protocol.MAX_OUTPUT + 1)
        assert service._finished(SimpleNamespace(returncode=0), folder, stderr, request, execution) == "output-limit"



@pytest.fixture
def stub(tmp_path):
    """A QEMU stand-in whose behaviour is chosen by `mode`; it records its pid in `pid`."""
    pidfile = tmp_path / "pid"

    def make(mode):
        path = tmp_path / f"qemu-{mode}"
        path.write_text(STUB.format(python=sys.executable, mode=mode, pidfile=str(pidfile)))
        path.chmod(0o755)
        return path

    make.pidfile = pidfile
    return make


@pytest.fixture
def volume():
    """A short directory: socket paths must fit the Unix socket length limit. Its store sits beside it."""
    path = Path(tempfile.mkdtemp(prefix="es-"))
    path.chmod(0o700)
    yield path
    shutil.rmtree(path, ignore_errors=True)
    shutil.rmtree(path.with_name(path.name + "-store"), ignore_errors=True)


@pytest.fixture
def service(volume, stub):
    processes = []

    def launch(mode="complete"):
        processes.append(start_service(volume, stub(mode)))
        return processes[-1]

    yield launch
    for process in processes:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)


def connect(volume, seconds=5):
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.settimeout(seconds)
    connection.connect(str(volume / protocol.SOCKET))
    return connection


def ask(volume, message):
    with connect(volume) as connection:
        connection.sendall(protocol.encode(message))
        return protocol.decode(protocol.read_line(connection, 10))


def run_request(end_ns=100, run=RUN, **changes):
    request = {**PARTS_TABLE, "run": run, "params": {"end_ns": end_ns}}
    request.update(changes)
    return request


def stage_inputs(volume, run=RUN):
    staged = volume / run
    staged.mkdir(mode=0o700)
    for name in ("flash.bin", "efuse.bin", "lab.script"):
        (staged / name).write_bytes(b"data")
    return staged


def backend_for(volume, binary):
    return execution.ServiceBackend(execution.places([volume])[0], binary, volume.with_name(volume.name + "-store"))


# --- protocol strictness -------------------------------------------------------------------------

@pytest.mark.parametrize("line", [
    b'{"schema":"trace.emulator/1","ping":true}',
    b'{"schema":"trace.emulator/1","ping":true}\r\n',
    b'{"schema":"trace.emulator/1","ping":true}\n\n',
    b'{"schema":"trace.emulator/1","ping":true,"ping":true}\n',
    b'{"schema":"trace.emulator/1","ping":NaN}\n',
    b'[]\n',
    b'{"schema":"trace.emulator/1","ping":true}\n' + b"x" * 5000,
    b"[" * 1500 + b"]" * 1500 + b"\n",
    '{"schema":"é"}\n'.encode(),
])
def test_decode_refuses_malformed_lines(line):
    with pytest.raises(protocol.ProtocolError):
        protocol.decode(line)


def test_decode_accepts_one_strict_object():
    assert protocol.decode(b'{"schema":"trace.emulator/1","ping":true}\n') == {"schema": protocol.SCHEMA, "ping": True}


def test_request_types_are_exact():
    for bad in (run_request(end_ns=True), run_request(end_ns=0), run_request(end_ns=1.0)):
        with pytest.raises(protocol.ProtocolError):
            protocol._request(bad)
    with pytest.raises(protocol.Refused, match="unsupported"):
        protocol._request(run_request(emulator="renode"))


# --- the service over real sockets ----------------------------------------------------------------

def test_ping_and_health_check_report_the_binary(service, volume, stub):
    service()
    answer = ask(volume, {"schema": protocol.SCHEMA, "ping": True})
    assert answer == {"ready": True, "supports": [
        {"emulator": "qemu-esp32", "chip": "esp32", "sha256": protocol.digest_file(stub("complete"))}]}
    assert protocol.check(volume) == 0


def test_health_check_fails_without_a_service(volume):
    assert protocol.check(volume) == 1


def test_socket_is_private_and_replaces_an_old_one(service, volume):
    (volume / protocol.SOCKET).write_text("x")
    service()
    assert (volume / protocol.SOCKET).is_socket()
    assert sorted(os.listdir(volume)) == [protocol.SOCKET]
    assert (volume / protocol.SOCKET).stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("line", [
    b'{"schema":"trace.emulator/1","ping":true}\n' + b"x" * 5000,
    b"[]\n",
    b"not json\n",
])
def test_malformed_first_lines_are_refused_invalid(service, volume, line):
    service()
    with connect(volume) as connection:
        connection.sendall(line)
        assert protocol.decode(protocol.read_line(connection, 10)) == {"refused": "invalid"}


def test_unknown_pair_is_unsupported_and_not_guessed(service, volume):
    service()
    assert ask(volume, run_request(emulator="renode")) == {"refused": "unsupported"}
    assert ask(volume, run_request(chip="rp2040")) == {"refused": "unsupported"}


def test_c6_refuses_wrong_chip_untrusted_options_and_missing_installation(service, volume):
    service()
    request = run_request(emulator="qemu-esp32c6", chip="esp32c6", params={"end_ns": 100, "sha256": "a" * 64})
    assert ask(volume, request) == {"refused": "unavailable"}
    assert ask(volume, {**request, "chip": "esp32"}) == {"refused": "unsupported"}
    for extra in ({"peer": {}}, {"binary": "/bin/sh"}, {"rom": "/work/rom"}, {"sha256": True}, {"realtime": True}):
        assert ask(volume, {**request, "params": {**request["params"], **extra}}) == {"refused": "invalid"}
    assert protocol.check(volume) == 0


def test_c6_controls_allow_lifecycle_but_refuse_unscheduled_gpio(volume, stub):
    request = protocol._request(run_request(emulator="qemu-esp32c6", chip="esp32c6",
                                            params={"end_ns": 100, "sha256": "a" * 64}))
    server = protocol.Service(volume, stub("complete"))
    user = protocol._UserRun(None, volume, request.part.profile)
    for control in (protocol.ALIVE, protocol.PAUSE, protocol.CONTINUE):
        assert user._obey(control)
    assert not user._obey(b"I 2 1\n")
    assert not user.outgoing
    caller, listener = socket.socketpair()
    with caller, listener:
        caller.sendall(b"I 2 1\n")
        assert server._commands(listener, bytearray(), bytearray(), request) == "invalid"


def test_c6_integrity_and_mismatch_are_checked_before_staging(volume, stub, monkeypatch):
    source = stub("complete")
    binary = source.parent / "bin" / "qemu-system-xtensa"
    binary.parent.mkdir()
    shutil.copy(source, binary)
    c6 = binary.with_name("qemu-system-riscv32")
    shutil.copy(binary, c6)
    rom = binary.parent.parent / "share/qemu/esp32c6_rev0_rom.elf"
    rom.parent.mkdir(parents=True, exist_ok=True)
    rom.write_bytes(b"test ROM")
    monkeypatch.setattr(protocol, "C6_ROM_SHA256", protocol.digest_file(rom))
    c6.with_suffix(".sha256").write_text(protocol.digest_file(c6) + "\n")
    server = protocol.Service(volume, binary)
    classic, c6_support = server.ready_answer()["supports"]
    assert c6_support["chip"] == "esp32c6" and c6_support["sha256"] != classic["sha256"]
    binary.unlink()
    assert protocol.Service(volume, binary).ready_answer()["supports"] == [c6_support]
    shutil.copy(source, binary)
    request = run_request(emulator="qemu-esp32c6", chip="esp32c6", params={"end_ns": 100, "sha256": "a" * 64})
    caller, listener = socket.socketpair()
    with caller, listener:
        caller.sendall(protocol.encode(request))
        assert not server._handle(listener)
        assert protocol.decode(protocol.read_line(caller, 1)) == {"refused": "version"}
    for path in (rom, c6):
        original = path.read_bytes()
        path.write_bytes(original + b"modified")
        assert server.ready_answer()["supports"] == [classic]
        path.write_bytes(original)

    def replace_after_handover(*args):
        staged = open_run(*args)
        rom.write_bytes(b"modified during staging")
        return staged

    open_run = server._run_folder
    monkeypatch.setattr(server, "_run_folder", replace_after_handover)
    monkeypatch.setattr(server, "_start", lambda request: pytest.fail("launch after changed ROM"))
    stage_inputs(volume)
    request["params"]["sha256"] = c6_support["sha256"]
    caller, listener = socket.socketpair()
    with caller, listener:
        caller.sendall(protocol.encode(request))
        assert not server._handle(listener)
        assert protocol.decode(protocol.read_line(caller, 1)) == {"refused": "unavailable"}
    assert not stub.pidfile.exists()


def test_run_without_staged_inputs_is_invalid(service, volume):
    service()
    assert ask(volume, run_request()) == {"refused": "invalid"}


def test_complete_run_answers_once_and_the_service_exits(service, volume):
    process = service()
    staged = stage_inputs(volume)
    with connect(volume) as connection:
        connection.sendall(protocol.encode(run_request()))
        assert protocol.decode(protocol.read_line(connection, 10))["accepted"] is True
        answer = protocol.decode(protocol.read_line(connection, 10))
    assert answer == {"exit": 0, "ended": "complete"}
    assert (staged / "tap.txt").is_file()
    assert process.wait(timeout=10) == 0


@pytest.mark.parametrize(("mode", "ended", "exit_code"), [
    ("complete", "complete", 0),
    ("fail", "exited", 3),
    ("silent", "exited", 0),
    ("oversize", "output-limit", 1),
    ("flood", "output-limit", None),
])
def test_every_ended_value_is_reported(service, volume, mode, ended, exit_code):
    service(mode)
    stage_inputs(volume)
    with connect(volume) as connection:
        connection.sendall(protocol.encode(run_request()))
        protocol.read_line(connection, 10)
        answer = protocol.decode(protocol.read_line(connection, 10))
    assert answer == {"exit": exit_code, "ended": ended}


def test_backstop_ends_a_run_as_timeout(volume, stub):
    """The limit is the constructor's; the service runs in this process with a one-second limit."""
    server = protocol.Service(volume, stub("hang"), run_seconds=1)
    server.open()
    stage_inputs(volume)
    thread = threading.Thread(target=server.serve, daemon=True)
    thread.start()
    with connect(volume, seconds=10) as connection:
        connection.sendall(protocol.encode(run_request()))
        protocol.read_line(connection, 10)
        assert protocol.decode(protocol.read_line(connection, 10)) == {"exit": None, "ended": "timeout"}
    thread.join(timeout=10)


def test_control_lines_reach_qemu_in_order(service, volume):
    service("echo")
    staged = stage_inputs(volume)
    with connect(volume) as connection:
        connection.sendall(protocol.encode(run_request()))
        protocol.read_line(connection, 10)
        connection.sendall(b"I 4 1\nI 5 0\n")
        assert protocol.decode(protocol.read_line(connection, 10)) == {"exit": 0, "ended": "complete"}
    assert (staged / "lab.events").read_text() == "trace-lab 1\nI 4 1\nI 5 0\n"


def test_invalid_control_line_refuses_the_run(service, volume):
    service("hang")
    stage_inputs(volume)
    with connect(volume) as connection:
        connection.sendall(protocol.encode(run_request()))
        protocol.read_line(connection, 10)
        connection.sendall(b"I 40 1\n")
        assert protocol.decode(protocol.read_line(connection, 10)) == {"refused": "invalid"}


@pytest.mark.parametrize("line", [b"P\n", b"C\n", b"K\n"])
def test_lines_of_a_users_run_are_no_control_lines_of_evidence(service, volume, line):
    service("hang")
    stage_inputs(volume)
    with connect(volume) as connection:
        connection.sendall(protocol.encode(run_request()))
        protocol.read_line(connection, 10)
        connection.sendall(line)
        assert protocol.decode(protocol.read_line(connection, 10)) == {"refused": "invalid"}


def test_control_lines_are_refused_for_an_entry_without_control(volume, stub):
    service = protocol.Service(volume, stub("hang"))
    request = protocol.Request(run=RUN, end_ns=100, part=protocol.Part(params=("end_ns",), control=False))
    left, right = socket.socketpair()
    try:
        right.sendall(b"I 4 1\n")
        assert service._commands(left, bytearray(), bytearray(), request) == "invalid"
    finally:
        left.close()
        right.close()


def test_a_second_connection_during_a_run_is_busy_but_ping_is_answered(service, volume):
    service("hang")
    stage_inputs(volume)
    run = connect(volume)
    try:
        run.sendall(protocol.encode(run_request()))
        assert protocol.decode(protocol.read_line(run, 10))["accepted"] is True
        assert ask(volume, run_request()) == {"refused": "busy"}
        assert ask(volume, {"schema": protocol.SCHEMA, "ping": True})["ready"] is True
    finally:
        run.close()


def test_worker_closing_the_connection_stops_qemu(service, volume, stub):
    process = service("hang")
    stage_inputs(volume)
    run = connect(volume)
    run.sendall(protocol.encode(run_request()))
    protocol.read_line(run, 10)
    pid = wait_for_pid(stub)
    run.close()
    assert process.wait(timeout=10) == 0
    assert not alive(pid)


@pytest.mark.skipif(sys.platform != "linux", reason="parent-death signal is Linux only")
def test_service_killed_during_a_run_takes_qemu_with_it(service, volume, stub):
    process = service("hang")
    stage_inputs(volume)
    run = connect(volume)
    run.sendall(protocol.encode(run_request()))
    protocol.read_line(run, 10)
    pid = wait_for_pid(stub)
    process.send_signal(signal.SIGKILL)
    process.wait(timeout=10)
    deadline = time.monotonic() + 5
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(pid)
    run.close()


def test_sigterm_kills_qemu_and_exits_zero(service, volume, stub):
    process = service("hang")
    stage_inputs(volume)
    run = connect(volume)
    run.sendall(protocol.encode(run_request()))
    protocol.read_line(run, 10)
    pid = wait_for_pid(stub)
    process.send_signal(signal.SIGTERM)
    assert process.wait(timeout=10) == 0
    assert not alive(pid)
    run.close()


def test_service_refuses_a_missing_binary(volume, tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_EMULATOR_DIR", str(volume))
    monkeypatch.setattr(protocol, "BINARY", str(tmp_path / "absent"))
    monkeypatch.setattr(protocol, "_harden", lambda: True)
    monkeypatch.setattr(protocol.signal, "signal", lambda *_args: None)
    assert protocol.main([]) == 1


@pytest.fixture
def pid_one(monkeypatch):
    monkeypatch.setattr(protocol.os, "getpid", lambda: 1)
    monkeypatch.setattr(protocol.os, "waitpid", lambda *_args: (0, 0))
    monkeypatch.setattr(protocol.time, "sleep", lambda _seconds: None)


def test_stop_container_processes_retries_refused_signals(monkeypatch, pid_one):
    kill = Mock(side_effect=[
        PermissionError(errno.EACCES, "permission denied"),
        PermissionError(errno.EPERM, "operation not permitted"),
        ProcessLookupError(errno.ESRCH, "no such process"),
    ])
    monkeypatch.setattr(protocol.os, "kill", kill)
    monkeypatch.setattr(protocol.time, "monotonic", lambda: 0)

    assert protocol.stop_container_processes() is True
    kill.assert_called_with(-1, signal.SIGKILL)
    assert kill.call_count == 3


def test_stop_container_processes_fails_at_deadline_if_signals_stay_refused(monkeypatch, pid_one):
    kill = Mock(side_effect=[
        PermissionError(errno.EACCES, "permission denied"),
        PermissionError(errno.EACCES, "permission denied"),
    ])
    monkeypatch.setattr(protocol.os, "kill", kill)
    monkeypatch.setattr(protocol, "STOP_SECONDS", 1)
    clock = iter((0, 0, 1))
    monkeypatch.setattr(protocol.time, "monotonic", lambda: next(clock))

    assert protocol.stop_container_processes() is False
    assert kill.call_count == 2


def test_stop_container_processes_does_not_retry_other_signal_errors(monkeypatch, pid_one):
    kill = Mock(side_effect=[
        OSError(errno.EINVAL, "invalid argument"),
        ProcessLookupError(errno.ESRCH, "no such process"),
    ])
    monkeypatch.setattr(protocol.os, "kill", kill)
    monkeypatch.setattr(protocol.time, "monotonic", lambda: 0)

    assert protocol.stop_container_processes() is False
    kill.assert_called_once_with(-1, signal.SIGKILL)


# --- the worker's back end -----------------------------------------------------------------------

def test_backend_ready_requires_the_same_binary(service, volume, stub):
    binary = stub("complete")
    service("complete")
    assert backend_for(volume, binary).ready() is True
    other = stub("fail")
    other.write_text(other.read_text() + "\n# different\n")
    assert backend_for(volume, other).ready() is False


def test_backend_ready_is_false_without_a_service(volume, stub):
    assert backend_for(volume, stub("complete")).ready() is False


def test_backend_runs_and_returns_the_engine_identity(service, volume, stub):
    binary = stub("complete")
    service("complete")
    backend = backend_for(volume, binary)
    with backend.stage(RUN, folder(volume)) as staged:
        staged.create("flash.bin", b"data")
        staged.create("efuse.bin", b"data")
        staged.create("lab.script", b"")
        engine = backend.execute(RUN, staged, 100, list)
    assert engine == "emulator:" + protocol.digest_file(binary)
    assert sorted(os.listdir(volume)) == [protocol.SOCKET]


def test_backend_pump_commands_are_delivered_in_order(service, volume, stub):
    binary = stub("echo")
    service("echo")
    backend = backend_for(volume, binary)
    commands = iter([[b"I 4 1\n"], [b"I 5 0\n"]])
    with backend.stage(RUN, folder(volume)) as staged:
        staged.create("flash.bin", b"data")
        staged.create("efuse.bin", b"data")
        staged.create("lab.script", b"")
        backend.execute(RUN, staged, 100, lambda: next(commands, []))
        assert (staged.path / "lab.events").read_text() == "trace-lab 1\nI 4 1\nI 5 0\n"


def test_backend_refuses_a_different_hash_in_the_answer(service, volume, stub, monkeypatch):
    binary = stub("complete")
    service("complete")
    backend = backend_for(volume, binary)
    monkeypatch.setattr(backend, "own_digest", lambda: "f" * 64)
    with backend.stage(RUN, folder(volume)) as staged:
        staged.create("flash.bin", b"data")
        staged.create("efuse.bin", b"data")
        staged.create("lab.script", b"")
        with pytest.raises(ValueError, match="refused|differs"):
            backend.execute(RUN, staged, 100, list)


def test_backend_stage_and_reap_leave_nothing_behind(service, volume, stub):
    backend = backend_for(volume, stub("complete"))
    with backend.stage(RUN, folder(volume)) as staged:
        staged.create("flash.bin", b"data")
    assert sorted(os.listdir(volume)) == []
    (volume / ("trace-" + RUN)).mkdir()
    (volume / RUN).mkdir()
    assert backend.reap(RUN) is True
    assert not (volume / RUN).exists()


def test_a_place_without_its_folder_holds_nothing_of_a_run(volume, stub):
    assert backend_for(volume / "absent", stub("complete")).reap(RUN) is True


@pytest.mark.parametrize("plant", ["link", "fifo", "directory", "oversized"])
def test_planted_output_is_never_followed_or_read(volume, stub, tmp_path, plant):
    """A planted entry where the service writes its outputs: the worker refuses it, never reads outside."""
    outside = tmp_path / "outside"
    outside.write_text("secret")
    backend = backend_for(volume, stub("complete"))
    with backend.stage(RUN, folder(volume)) as staged:
        staged.create("flash.bin", b"data")
        staged.create("efuse.bin", b"data")
        staged.create("lab.script", b"")
        target = volume / (".new-" + RUN) / "tap.txt"
        if plant == "link":
            target.symlink_to(outside)
        elif plant == "fifo":
            os.mkfifo(target)
        elif plant == "directory":
            target.mkdir()
        else:
            target.write_bytes(b"x" * (17 * 1024 * 1024))
        with pytest.raises(ValueError):
            execution._check_outputs(staged)
            backend.execute(RUN, staged, 100, list)
    assert outside.read_text() == "secret"


def test_planted_link_at_the_socket_is_not_connected(volume, tmp_path, stub):
    victim = volume.parent / (volume.name + "-victim.sock")
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(victim))
    listener.listen(1)
    (volume / protocol.SOCKET).symlink_to(victim)
    backend = backend_for(volume, stub("complete"))
    assert backend.ready() is False
    listener.close()
    victim.unlink(missing_ok=True)


def test_planted_entry_between_mkdir_and_first_write_cannot_redirect_the_write(volume, stub, tmp_path,
                                                                              monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    backend = backend_for(volume, stub("complete"))
    original_create = execution.RunFolder.create

    def plant_then_create(self, name, data):
        if name == "flash.bin":
            (volume / (".new-" + RUN) / "efuse.bin").symlink_to(outside / "efuse.bin")
        return original_create(self, name, data)

    monkeypatch.setattr(execution.RunFolder, "create", plant_then_create)
    with pytest.raises(FileExistsError), backend.stage(RUN, folder(volume)) as staged:
        staged.create("flash.bin", b"data")
        staged.create("efuse.bin", b"data")
    assert not (outside / "efuse.bin").exists()
    assert sorted(os.listdir(volume)) == []


def test_a_staged_run_survives_a_restart_of_the_service(service, volume, stub):
    first = service("complete")
    backend = backend_for(volume, stub("complete"))
    with backend.stage(RUN, folder(volume)) as staged:
        staged.create("flash.bin", b"data")
        staged.create("efuse.bin", b"data")
        staged.create("lab.script", b"")
        first.kill()
        first.wait(timeout=10)
        (volume / protocol.SOCKET).unlink(missing_ok=True)
        service("complete")
        assert backend.execute(RUN, staged, 100, list).startswith("emulator:")
    assert sorted(os.listdir(volume)) == [protocol.SOCKET]


def test_paused_service_is_bounded_by_the_limits(volume, stub, monkeypatch):
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(volume / protocol.SOCKET))
    listener.listen(4)
    monkeypatch.setattr(execution, "_CONNECT_SECONDS", 0.2)
    monkeypatch.setattr(execution, "_PING_SECONDS", 0.2)
    monkeypatch.setattr(execution, "_BUSY_SECONDS", 0.2)
    monkeypatch.setattr(execution, "_WALL_SECONDS", 0.5)
    monkeypatch.setattr(execution, "_DRAIN_SECONDS", 0.5)
    backend = backend_for(volume, stub("complete"))
    started = time.monotonic()
    assert backend.ready() is False
    with backend.stage(RUN, folder(volume)) as staged:
        staged.create("flash.bin", b"data")
        staged.create("efuse.bin", b"data")
        staged.create("lab.script", b"")
        with pytest.raises(ValueError):
            backend.execute(RUN, staged, 100, list)
    assert time.monotonic() - started < 10
    listener.close()


# --- the worker reading the service's answers ----------------------------------------------------

@pytest.fixture
def fake_service(volume):
    """A socket that answers the run request with the given lines, then closes."""
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(volume / protocol.SOCKET))
    listener.listen(4)
    replies = []

    def serve(accepted, final):
        def run():
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(5)
                protocol.read_line(connection, 10)
                staged = volume / RUN
                for name in ("tap.txt", "lab.events", "uart.log"):
                    (staged / name).write_text("trace\n")
                connection.sendall(accepted)
                if final is not None:
                    connection.sendall(final)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        replies.append(thread)

    yield serve
    listener.close()


def accepted_line(digest):
    return protocol.encode({"accepted": True, "sha256": digest})


def run_against(volume, binary, fake_service, accepted, final):
    backend = backend_for(volume, binary)
    fake_service(accepted, final)
    with backend.stage(RUN, folder(volume)) as staged:
        staged.create("flash.bin", b"data")
        staged.create("efuse.bin", b"data")
        staged.create("lab.script", b"")
        return backend.execute(RUN, staged, 100, list)


@pytest.mark.parametrize("final", [
    b'{"exit":0,"exit":0,"ended":"complete"}\n',
    b'{"exit":0,"ended":"complete"}\n{"exit":0,"ended":"complete"}\n',
    b"[" * 1500 + b"]" * 1500 + b"\n",
    b"x" * 5000,
    b'{"exit":0,"ended":"complete"}',
    b'{"exit":0,"ended":"exited"}\n',
    b'{"exit":null,"ended":"timeout"}\n',
    b'{"exit":null,"ended":"output-limit"}\n',
    b'{"exit":1,"ended":"complete"}\n',
    b'{"exit":0.0,"ended":"complete"}\n',
    b'{"refused":"invalid"}\n',
])
def test_worker_accepts_only_a_complete_zero_exit(volume, stub, fake_service, final):
    binary = stub("complete")
    with pytest.raises(ValueError):
        run_against(volume, binary, fake_service, accepted_line(protocol.digest_file(binary)), final)


@pytest.mark.parametrize("accepted", [
    b'{"accepted":true,"accepted":true,"sha256":"x"}\n',
    b"[" * 1500 + b"]" * 1500 + b"\n",
    b"x" * 5000,
])
def test_worker_refuses_a_malformed_accepted_line(volume, stub, fake_service, accepted):
    binary = stub("complete")
    with pytest.raises(ValueError):
        run_against(volume, binary, fake_service, accepted, None)


def test_worker_accepts_a_complete_answer_and_names_the_binary(volume, stub, fake_service):
    binary = stub("complete")
    engine = run_against(volume, binary, fake_service, accepted_line(protocol.digest_file(binary)),
                         protocol.encode({"exit": 0, "ended": "complete"}))
    assert engine == "emulator:" + protocol.digest_file(binary)


def test_a_slow_sender_cannot_extend_the_limit_for_one_line():
    reader, writer = socket.socketpair()
    stopped = threading.Event()

    def drip():
        while not stopped.wait(0.02):
            writer.send(b"x")

    sender = threading.Thread(target=drip)
    sender.start()
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            protocol.read_line(reader, 0.3)
        assert time.monotonic() - started < 2
    finally:
        stopped.set()
        sender.join()
        reader.close()
        writer.close()


def test_service_outlives_the_restart_delay_only_as_pid_one(monkeypatch):
    pauses = []
    monkeypatch.setattr(protocol.time, "sleep", pauses.append)
    monkeypatch.setattr(protocol.time, "monotonic", lambda: 103.0)
    protocol.wait_out_restart_delay(100.0)
    assert pauses == []
    monkeypatch.setattr(protocol.os, "getpid", lambda: 1)
    protocol.wait_out_restart_delay(100.0)
    protocol.wait_out_restart_delay(50.0)
    assert pauses == [protocol.MIN_LIFE_SECONDS - 3.0, 0.0]


# --- regression: the service lock, clean-up races, the command line -----------------------------

def test_only_the_worker_holding_the_service_lock_is_ready(volume, stub, service):
    binary = stub("complete")
    service("complete")
    first = backend_for(volume, binary)
    second = backend_for(volume, binary)
    assert first.ready() is True
    assert first.ready() is True
    assert (volume.with_name(volume.name + "-store") / "firmware-workers" / "service.lock").is_file()

    def refuse(*_args):
        raise AssertionError("connected without the lock")

    second._connect = refuse
    assert second.ready() is False


def test_a_worker_without_the_lock_does_not_touch_the_volume(volume, stub, service):
    binary = stub("complete")
    service("complete")
    holder = backend_for(volume, binary)
    assert holder.ready() is True
    (volume / "leftover").write_text("x")
    other = backend_for(volume, binary)
    with pytest.raises(ValueError, match="service lock"), other.stage(RUN, folder(volume)):
        pass
    assert (volume / "leftover").exists()


def test_the_service_lock_is_released_when_its_holder_dies(volume, stub, service):
    binary = stub("complete")
    service("complete")
    store = volume.with_name(volume.name + "-store")
    holder = subprocess.Popen(
        [sys.executable, "-c",
         ("import sys, time; from pathlib import Path; from tracecad.firmware.execution import ServiceBackend, places;"
          "b = ServiceBackend(places([Path(sys.argv[1])])[0], Path(sys.argv[2]), Path(sys.argv[3]));"
          "print(b.ready(), flush=True); time.sleep(60)"), str(volume), str(binary), str(store)],
        stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)},
    )
    try:
        assert holder.stdout.readline().strip() == "True"
        assert backend_for(volume, binary).ready() is False
        holder.kill()
        holder.wait(timeout=10)
        assert backend_for(volume, binary).ready() is True
    finally:
        holder.kill()
        holder.wait(timeout=10)


def test_entries_that_vanish_before_their_clean_up_are_not_errors(tmp_path, monkeypatch):
    base = tmp_path / "vol"
    base.mkdir()
    (base / "gone").write_text("x")
    (base / "remaining").write_text("x")
    (base / "also-remaining").write_text("x")
    real_listdir = os.listdir
    vanished = False

    def listdir(path_or_fd):
        nonlocal vanished
        names = real_listdir(path_or_fd)
        if not vanished and path_or_fd == descriptor:
            vanished = True
            (base / "gone").unlink()
        return names

    descriptor = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
    try:
        monkeypatch.setattr(protocol.os, "listdir", listdir)
        assert protocol.clear_entries(descriptor, older_than=time.time() + 60) is True
        assert vanished
        assert not real_listdir(base)
    finally:
        os.close(descriptor)


def test_an_entry_removed_by_someone_else_during_removal_is_success(tmp_path, monkeypatch):
    base = tmp_path / "vol"
    (base / "tree").mkdir(parents=True)
    (base / "file").write_text("x")
    real_unlink, real_open = os.unlink, protocol.open_private_directory

    def unlink_then_vanish(name, *args, **kwargs):
        real_unlink(name, *args, **kwargs)
        raise FileNotFoundError(name)

    def open_after_vanish(name, parent):
        (base / name).rmdir()
        raise FileNotFoundError(name)

    descriptor = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
    try:
        monkeypatch.setattr(protocol.os, "unlink", unlink_then_vanish)
        assert protocol.remove_entry(descriptor, "file") is True
        monkeypatch.setattr(protocol.os, "unlink", real_unlink)
        monkeypatch.setattr(protocol, "open_private_directory", open_after_vanish)
        assert protocol.remove_entry(descriptor, "tree") is True
        monkeypatch.setattr(protocol, "open_private_directory", real_open)
    finally:
        os.close(descriptor)
    assert list(base.iterdir()) == []


def test_the_service_command_line_takes_only_check(monkeypatch, tmp_path):
    with pytest.raises(SystemExit):
        protocol.main(["--volume", str(tmp_path)])
    with pytest.raises(SystemExit):
        protocol.main(["--run-seconds", "1"])
    monkeypatch.setenv("TRACE_EMULATOR_DIR", str(tmp_path))
    assert protocol.main(["--check"]) == 1


def test_realtime_parameter_is_optional_and_strict():
    assert protocol._request(run_request()).realtime is False
    assert protocol._request(run_request(params={'end_ns': 100, 'realtime': True})).realtime is True
    assert protocol._request(run_request(params={'end_ns': 100, 'realtime': False})).realtime is False
    for params in ({'end_ns': 100, 'realtime': 1}, {'end_ns': 100, 'other': True}):
        with pytest.raises(protocol.ProtocolError):
            protocol._request(run_request(params=params))


def test_stop_service_run_reaps_and_returns_identity(volume, stub, service):
    binary = stub('hang')
    process = service('hang')
    backend = backend_for(volume, binary)
    calls = []
    def pump():
        while not all((volume / RUN / name).exists() for name in execution.OUTPUTS):
            time.sleep(0.01)
        calls.append(1)
        return execution.STOP if len(calls) == 3 else []
    with backend.stage(RUN, folder(volume)) as staged:
        for name in ('flash.bin', 'efuse.bin', 'lab.script'):
            staged.create(name, b'data')
        started = time.monotonic()
        assert backend.execute(RUN, staged, 100, pump, realtime=True) == 'emulator:' + protocol.digest_file(binary)
        elapsed = time.monotonic() - started
        print(f"service stop: {elapsed:.3f}s")
        assert elapsed < 5
        args = json.loads(Path(str(stub.pidfile) + ".args").read_text())
        assert args[args.index("-icount") + 1] == "shift=3,align=off,sleep=on"
        assert not alive(wait_for_pid(stub))
        assert not backend._unconfirmed.exists()
        assert len(calls) == 3
    process.wait(timeout=10)
    service('hang')
    assert backend.ready()


def test_service_stop_before_outputs_is_an_error(volume, stub, service):
    binary = stub('no-output')
    service('no-output')
    backend = backend_for(volume, binary)
    with backend.stage(RUN, folder(volume)) as staged:
        for name in ('flash.bin', 'efuse.bin', 'lab.script'):
            staged.create(name, b'data')
        with pytest.raises(ValueError, match='missing QEMU output'):
            backend.execute(RUN, staged, 100, lambda: execution.STOP)
    assert not backend._unconfirmed.exists()


# --- what goes over the socket for evidence and kisi: the bytes of the first release that had them ---------------

def recorded_request(volume, first_answer, ask_it):
    """The first line that a client sends to a service which answers with these lines."""
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(volume / protocol.SOCKET))
    listener.listen(4)
    lines = []

    def serve():
        connection, _ = listener.accept()
        with connection:
            lines.append(connection.recv(protocol.MAX_LINE))
            connection.sendall(first_answer)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        with pytest.raises(ValueError):
            ask_it()
    finally:
        thread.join(timeout=10)
        listener.close()
    return lines[0]


@pytest.mark.parametrize(("options", "params"), [
    ({}, b'{"end_ns":60000000000}'), ({"realtime": True}, b'{"end_ns":60000000000,"realtime":true}')])
def test_the_request_of_an_evidence_run(volume, stub, options, params):
    backend = backend_for(volume, stub("complete"))
    with backend.stage(RUN, folder(volume)) as staged:
        for name in execution.INPUTS:
            staged.create(name, b"data")
        sent = recorded_request(volume, b'{"refused":"invalid"}\n',
                                lambda: backend.execute(RUN, staged, 60_000_000_000, list, **options))
    assert sent == (b'{"schema":"trace.emulator/1","run":"' + RUN.encode()
                    + b'","emulator":"qemu-esp32","chip":"esp32","params":' + params + b"}\n")


def test_the_request_for_kisi(volume):
    client = execution.KisiClient(execution.places([volume])[0], volume.with_name(volume.name + "-store"))
    sent = recorded_request(volume, b'{"refused":"busy"}\n', lambda: client._exchange(RUN, "quick"))
    assert sent == (b'{"schema":"trace.emulator/1","run":"' + RUN.encode()
                    + b'","kisi":"eec369045c5183a123e2d51a86444e43376b8059c1483b1f0d7b247affea97cd","mode":"quick"}\n')


def test_the_answers_to_an_evidence_run_and_a_ping(service, volume, stub):
    service()
    stage_inputs(volume)
    digest = protocol.digest_file(stub("complete")).encode()

    def said(connection):
        return protocol.read_line(connection, 10)

    with connect(volume) as connection:
        connection.sendall(b'{"schema":"trace.emulator/1","ping":true}\n')
        assert said(connection) == b'{"ready":true,"supports":[{"emulator":"qemu-esp32","chip":"esp32","sha256":"' + digest + b'"}]}\n'
    with connect(volume) as connection:
        connection.sendall(b'{"schema":"trace.emulator/1","run":"' + RUN.encode()
                           + b'","emulator":"qemu-esp32","chip":"esp32","params":{"end_ns":100}}\n')
        data = b""
        while chunk := connection.recv(4096):
            data += chunk
    assert data == b'{"accepted":true,"sha256":"' + digest + b'"}\n{"exit":0,"ended":"complete"}\n'


def test_the_service_starts_qemu_for_evidence_with_these_arguments(service, volume, stub):
    service()
    root = str(stage_inputs(volume))
    with connect(volume) as connection:
        connection.sendall(protocol.encode(run_request()))
        protocol.read_line(connection, 10)
        protocol.read_line(connection, 10)
    assert json.loads(Path(str(stub.pidfile) + ".args").read_text()) == [
        "-machine", "esp32,trace-end-ns=100", "-smp", "2", "-display", "none", "-monitor", "none",
        "-accel", "tcg,tb-size=128", "-icount", "shift=3,align=off,sleep=off", "-seed", "1",
        "-rtc", "base=2026-01-01T00:00:00,clock=vm", "-drive", f"file={root}/flash.bin,if=mtd,format=raw",
        "-drive", f"file={root}/efuse.bin,if=none,format=raw,id=efuse",
        "-global", "driver=nvram.esp32.efuse,property=drive,value=efuse", "-serial", f"file:{root}/uart.log",
        "-chardev", f"file,id=tap,path={root}/tap.txt", "-global", "driver=esp32.gpio,property=tap,value=tap",
        "-nic", "none", "-global", f"driver=esp32.gpio,property=lab-script,value={root}/lab.script",
        "-chardev", f"file,id=lab-events,path={root}/lab.events",
        "-global", "driver=esp32.gpio,property=lab-events,value=lab-events",
        "-chardev", "stdio,id=lab-control,signal=off", "-global", "driver=esp32.gpio,property=lab-control,value=lab-control",
        "-global", f"driver=esp32.gpio,property=lab-clock,value={root}/lab.clock"]


@pytest.mark.parametrize("changes", [{"realtime": True}, {"peer": {"hostname": "api.example.com", "path": "/", "message": "hello"}}])
def test_a_sleeping_chip_without_an_allowance_gets_no_clock(volume, stub, changes):
    """With one, its idle waits would be cut into short steps."""
    request = protocol._request(run_request(params={"end_ns": 100, **changes}))
    stage_inputs(volume)
    process, stderr = protocol.Service(volume, stub("complete"))._start(request)
    process.wait(timeout=10)
    process.stdin.close()
    stderr.close()
    if request.peer is not None:
        process.peer_socket.close()
    arguments = json.loads(Path(str(stub.pidfile) + ".args").read_text())
    assert "shift=3,align=off,sleep=on" in arguments
    assert not any("lab-clock" in argument for argument in arguments)


# --- the fixed clock of evidence -----------------------------------------------------------------

@pytest.fixture
def fake_clock(monkeypatch):
    """Time for the back end that passes only while it sleeps."""
    now = [1000.0]

    def sleep(seconds):
        now[0] += seconds
        time.sleep(0)

    monkeypatch.setattr(execution, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=sleep))
    return now


def test_evidence_ends_after_120_seconds_on_the_wall(tmp_path, fake_clock):
    near, far = socket.socketpair()
    with near, far, pytest.raises(ValueError, match="wall timeout"):
        execution._service_run(near, folder(tmp_path), list, bytearray())
    assert 1120 <= fake_clock[0] < 1121
    assert protocol.RUN_SECONDS == 130


def test_evidence_may_say_nothing_for_82_seconds(tmp_path, fake_clock):
    near, far = socket.socketpair()
    with near, far:
        answered = []

        def pump():
            if fake_clock[0] >= 1082 and not answered:
                answered.append(far.send(b'{"exit":0,"ended":"complete"}\n'))
            return []

        assert execution._service_run(near, folder(tmp_path), pump, bytearray()) == {"exit": 0, "ended": "complete"}
    assert fake_clock[0] >= 1082


# --- runs of users ---------------------------------------------------------------------------------

LONG_NS = 3_600_000_000_000


class Allowance:
    """Asks `rule(reached)` at every look, and keeps what it was told."""

    directory, memory_bytes = Path(), 0

    def __init__(self, rule=lambda _reached: True):
        self.rule = rule
        self.told = []
        self.said = []  # What the back end says beside the looks, and how many looks came before it.

    def tick(self, reached, can_pause):
        self.told.append((time.monotonic(), reached, can_pause))
        return self.rule(reached)

    def accepted(self, engine):
        self.engine = engine
        self.said.append(("accepted", len(self.told)))

    def stands_still(self):
        self.said.append(("stands still", len(self.told)))

    def emulator_ended(self):
        self.said.append(("ended", len(self.told)))


@pytest.fixture
def users_run(volume, stub, service):
    """Runs the stand-in as a user's run. Returns the engine and the number of steps in its serial output."""
    def run(mode, allowance, pump=list, end_ns=LONG_NS, at_end=lambda: None, **options):
        service(mode)
        backend = backend_for(volume, stub(mode))
        with backend.stage(RUN, folder(volume)) as staged:
            for name in execution.INPUTS:
                staged.create(name, b"data")
            run.staged = staged
            try:
                return backend.execute(RUN, staged, end_ns, pump, allowance=allowance, **options), steps(staged)
            finally:
                at_end()

    run.unconfirmed = volume.with_name(volume.name + "-store") / "firmware-workers" / "service.unconfirmed"
    return run


def steps(staged):
    return (staged.path / "uart.log").read_text().count("s")


def test_a_users_run_may_last_longer_and_says_how_far_it_is(users_run, stub):
    allowance = Allowance()
    engine, done = users_run("steps", allowance)
    assert engine == "emulator:" + protocol.digest_file(stub("steps"))
    assert done == 100
    arguments = json.loads(Path(str(stub.pidfile) + ".args").read_text())
    assert arguments[1] == f"esp32,trace-end-ns={LONG_NS}"
    reached = [place for _, place, _ in allowance.told if place is not None]
    assert allowance.told[0][1:] == (None, False)
    assert [place.share for place in reached] == sorted(place.share for place in reached)
    assert len({place.share for place in reached}) > 5
    assert (reached[-1].axis, reached[-1].end) == ("s", 3600.0)


@pytest.mark.parametrize("end_ns", [0, protocol.LONGEST_NS + 1])
def test_the_chip_time_of_a_users_run_has_the_bounds_of_the_notation(volume, stub, end_ns):
    with pytest.raises(ValueError, match="execution parameters"):
        backend_for(volume, stub("complete")).execute(RUN, None, end_ns, list, allowance=Allowance())
    with pytest.raises(protocol.ProtocolError):
        protocol._request(run_request(params={"end_ns": end_ns, "allowance": True}))
    assert protocol._request(run_request(params={"end_ns": protocol.LONGEST_NS, "allowance": True})).allowance is True


def test_one_worker_holds_a_place_whose_service_does_not_answer(volume, stub):
    first, second = (backend_for(volume, stub("complete")) for _ in range(2))
    assert first.hold() and first.hold()
    assert not first.ready()
    assert not second.hold()
    first.close()
    assert second.hold()
    second.close()


def test_a_longer_run_needs_the_allowance(volume, stub):
    with pytest.raises(ValueError, match="execution parameters"):
        backend_for(volume, stub("complete")).execute(RUN, None, 60_000_000_001, list)
    with pytest.raises(protocol.ProtocolError):
        protocol._request(run_request(params={"end_ns": 60_000_000_001}))


def test_a_paused_run_stands_still_and_goes_on_where_it_was(users_run):
    seen = []

    def rule(_reached):
        now = time.monotonic()
        if not seen and staged_steps(users_run) < 20:
            return True
        seen.append((now, staged_steps(users_run)))
        return now - seen[0][0] >= 2

    _, done = users_run("steps", Allowance(rule))
    still = {count for at, count in seen if 0.5 <= at - seen[0][0] < 1.9}
    assert len(still) == 1
    assert done == 100


@pytest.mark.parametrize("realtime", [False, True])
def test_the_acceptance_is_said_also_for_a_run_that_never_shows_a_clock(users_run, realtime):
    allowance = Allowance()
    engine, _ = users_run("complete", allowance, realtime=realtime)
    assert allowance.engine == engine
    assert allowance.said[0] == ("accepted", 1)
    assert [what for what, _ in allowance.said] == ["accepted", "ended"]
    assert all(place is None for _, place, _ in allowance.told)


def test_a_run_that_is_refused_was_never_accepted(volume, stub, monkeypatch):
    monkeypatch.setattr(execution, "_BUSY_SECONDS", 0)
    serve_refusals(volume)
    allowance, backend = Allowance(), backend_for(volume, stub("complete"))
    with pytest.raises(ValueError, match="refused"), backend.stage(RUN, folder(volume)) as staged:
        backend.execute(RUN, staged, LONG_NS, list, allowance=allowance)
    assert allowance.said == []


def serve_refusals(volume):
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(volume / protocol.SOCKET))
    listener.listen()

    def refuse():
        with listener, listener.accept()[0] as connection:
            connection.recv(protocol.MAX_LINE)
            connection.sendall(b'{"refused":"busy"}\n')

    threading.Thread(target=refuse, daemon=True).start()


def test_the_time_of_a_run_ends_before_its_container_is_cleaned(users_run, monkeypatch):
    allowance, drained = Allowance(), []
    drain = execution._drain
    monkeypatch.setattr(execution, "_drain", lambda *args: drained.append(allowance.said[-1][0]) or drain(*args))
    users_run("complete", allowance)
    assert drained == ["ended"]


def test_a_pause_is_confirmed_once_and_each_one_anew(users_run):
    """Two pauses. Each is confirmed after the answer False, and before the next True."""
    answers = []

    def rule(_reached):
        done = staged_steps(users_run)
        paused = (20 <= done < 60 and len(answers) - answers.count(True) < 6) or (
            done >= 60 and len(answers) - answers.count(True) < 12)
        answers.append(not paused)
        return not paused

    allowance = Allowance(rule)
    _, done = users_run("steps", allowance)
    confirmed = [looks for what, looks in allowance.said if what == "stands still"]
    assert done == 100
    assert len(confirmed) == 2
    assert all(answers[looks - 1] is False for looks in confirmed)
    assert True in answers[confirmed[0]:confirmed[1]]


def attendance_on(tmp_path, answers):
    """An attendance whose allowance gives `answers`, and the lines that it writes."""
    allowance, lines = Allowance(lambda _reached: answers.pop(0) if answers else True), []
    attendance = execution._Attendance(folder(tmp_path), 100, allowance, "engine", realtime=False)
    attendance.started()
    return attendance, allowance, lambda line: lines.append(bytes(line)) or len(line)


def test_a_late_confirmation_of_an_earlier_pause_is_not_handed_on(tmp_path, monkeypatch):
    monkeypatch.setattr(execution, "TICK_S", 0)
    attendance, allowance, write = attendance_on(tmp_path, [False, True, False, False, False, False, False])
    # Asked at the looks 1 and 3 to 6: the answer to the first pause comes once the second one has begun.
    ended = iter([None] * 7 + ["over"])
    confirmed = iter([0, 1, 1, 1, 2])
    assert attendance.follow(write, list, lambda: next(ended), lambda: next(confirmed)) == "over"
    assert [(what, looks) for what, looks in allowance.said if what == "stands still"] == [("stands still", 6)]


def test_a_pause_without_a_confirmation_is_not_said_to_hold(tmp_path, monkeypatch):
    monkeypatch.setattr(execution, "TICK_S", 0)
    attendance, allowance, write = attendance_on(tmp_path, [False] * 5)
    ended = iter([None] * 5 + ["over"])
    attendance.follow(write, list, lambda: next(ended), lambda: 0)
    assert [what for what, _ in allowance.said] == ["accepted", "ended"]


def staged_steps(users_run):
    try:
        return steps(users_run.staged)
    except (AttributeError, FileNotFoundError):
        return 0


def test_a_live_view_is_never_asked_to_pause(users_run):
    allowance = Allowance()
    users_run("steps", allowance, realtime=True)
    assert {can_pause for _, _, can_pause in allowance.told} == {False}


@pytest.mark.parametrize("paused", [False, True])
def test_a_run_ended_from_outside_leaves_no_process_and_its_outputs(users_run, stub, paused):
    ends_at = []

    def rule(_reached):
        if staged_steps(users_run) < 20:
            return True
        ends_at.append(time.monotonic())
        if ends_at[-1] - ends_at[0] >= 0.6:
            raise Ended("LIMIT")
        return not paused

    def at_end():
        assert not alive(wait_for_pid(stub))
        assert 20 <= staged_steps(users_run) < 100
        assert not users_run.unconfirmed.exists()

    with pytest.raises(Ended) as ended:
        users_run("steps", Allowance(rule), at_end=at_end)
    assert (ended.value.code, len(ends_at) > 1) == ("LIMIT", True)


def test_the_pump_may_end_a_users_run(users_run, stub):
    def pump():
        if staged_steps(users_run) >= 20:
            raise Ended("STORAGE")
        return []

    with pytest.raises(Ended) as ended:
        users_run("steps", Allowance(), pump, at_end=lambda: wait_for_pid(stub))
    assert ended.value.code == "STORAGE"
    assert not alive(wait_for_pid(stub))


@pytest.mark.parametrize(("mode", "code"), [("SIGKILL", "MEMORY"), ("SIGXFSZ", "OUTPUT")])
def test_an_end_that_the_kernel_brought_has_a_code(users_run, mode, code):
    with pytest.raises(Ended) as ended:
        users_run(mode, Allowance())
    assert ended.value.code == code
    assert not users_run.unconfirmed.exists()


@pytest.mark.parametrize(("mode", "words"), [
    ("SIGKILL", "exited unsuccessfully"), ("SIGXFSZ", "output limit exceeded"), ("oversize", "output limit exceeded")])
def test_evidence_that_the_kernel_ended_is_an_error(users_run, mode, words):
    with pytest.raises(ValueError, match=words):
        users_run(mode, None, end_ns=100)


@pytest.mark.parametrize(("allowance", "end_ns"), [(Allowance(), LONG_NS), (None, 100)])
def test_an_older_emulator_is_named(users_run, allowance, end_ns):
    with pytest.raises(execution.OldImage, match="Build it again"):
        users_run("old-image", allowance, end_ns=end_ns)


def test_the_pump_of_evidence_reads_the_clock_of_the_service(users_run):
    seen = []

    def pump():
        seen.append(users_run.staged.clock())
        return []

    users_run("steps", None, pump, end_ns=100)
    shown = [at_ns for at_ns in seen if at_ns is not None]
    assert shown == sorted(shown) and len(set(shown)) > 5


@pytest.mark.parametrize("mode", ["fail", "silent", "flood"])
def test_other_ends_of_a_users_run_are_errors(users_run, mode):
    with pytest.raises(ValueError, match="exited unsuccessfully|did not complete"):
        users_run(mode, Allowance())


def test_a_slow_database_does_not_take_the_sign_of_life(volume, stub, monkeypatch):
    """The look at the allowance blocks for longer than the service accepts silence."""
    monkeypatch.setattr(protocol, "SILENCE_SECONDS", 1)
    server = serve_here(volume, stub("steps"))
    backend = backend_for(volume, stub("steps"))
    slept = []

    def rule(_reached):
        if len(slept) == 1:
            time.sleep(2.5)
        slept.append(1)
        return True

    with backend.stage(RUN, folder(volume)) as staged:
        for name in execution.INPUTS:
            staged.create(name, b"data")
        backend.execute(RUN, staged, LONG_NS, list, allowance=Allowance(rule))
    server.join(timeout=10)
    assert len(slept) >= 2


def serve_here(volume, binary):
    server = protocol.Service(volume, binary)
    server.open()
    thread = threading.Thread(target=server.serve, daemon=True)
    thread.start()
    return thread


def users_request():
    return run_request(params={"end_ns": LONG_NS, "allowance": True})


def test_a_worker_that_says_nothing_loses_its_run(volume, stub, monkeypatch):
    monkeypatch.setattr(protocol, "SILENCE_SECONDS", 1)
    server = serve_here(volume, stub("hang"))
    stage_inputs(volume)
    with connect(volume) as connection:
        connection.sendall(protocol.encode(users_request()))
        protocol.read_line(connection, 10)
        for _ in range(8):
            connection.sendall(b"K\n")
            time.sleep(0.2)
        assert alive(wait_for_pid(stub))
        assert protocol.decode(protocol.read_line(connection, 10)) == {"exit": None, "ended": "silence"}
    server.join(timeout=10)
    assert not alive(wait_for_pid(stub))


def test_a_users_run_has_no_wall_clock_in_the_service(volume, stub):
    server = protocol.Service(volume, stub("steps"), run_seconds=0.2)
    server.open()
    threading.Thread(target=server.serve, daemon=True).start()
    stage_inputs(volume)
    with connect(volume) as connection:
        connection.sendall(protocol.encode(users_request()))
        protocol.read_line(connection, 10)
        assert protocol.decode(protocol.read_line(connection, 20)) == {"exit": 0, "ended": "complete"}


def test_the_service_answers_each_pause_only_when_the_emulator_stands_still(service, volume, stub):
    service("steps")
    staged = stage_inputs(volume)
    with connect(volume) as connection:
        connection.sendall(protocol.encode(users_request()))
        protocol.read_line(connection, 10)
        connection.sendall(b"P\nC\nP\n")
        assert receive_exactly(connection, 4) == b"S\nS\n"
        done = (staged / "uart.log").read_text() if (staged / "uart.log").exists() else ""
        time.sleep(0.3)
        assert done == ((staged / "uart.log").read_text() if (staged / "uart.log").exists() else "")
        connection.sendall(b"C\n")
        assert protocol.decode(protocol.read_line(connection, 20)) == {"exit": 0, "ended": "complete"}


def receive_exactly(connection, size):
    data = b""
    while len(data) < size:
        chunk = connection.recv(size - len(data))
        assert chunk, f"closed after {data!r}"
        data += chunk
    return data


def test_an_unknown_line_ends_a_users_run(service, volume):
    service("hang")
    stage_inputs(volume)
    with connect(volume) as connection:
        connection.sendall(protocol.encode(users_request()))
        protocol.read_line(connection, 10)
        connection.sendall(b"K\nP \n")
        assert protocol.decode(protocol.read_line(connection, 10)) == {"refused": "invalid"}


def test_a_worker_that_never_ends_its_line_is_silent(monkeypatch):
    now = [10.0]
    monkeypatch.setattr(protocol, "time", SimpleNamespace(monotonic=lambda: now[0]))
    run = protocol._UserRun(SimpleNamespace(), Path("/"))
    near, far = socket.socketpair()
    with near, far:
        near.setblocking(False)
        far.sendall(b"I 5")
        now[0] = 69.9
        assert run.listen(near) is None
        far.sendall(b" ")
        now[0] = 70.1
        assert run.listen(near) == "silence"


@pytest.fixture
def stopping(monkeypatch):
    """A user's run on a volume with room, and what the kernel says about its process when it is asked."""
    monkeypatch.setattr(protocol.os, "statvfs", lambda _path: SimpleNamespace(f_bavail=64, f_frsize=2**20))
    kernel = SimpleNamespace(answer=(0, 0))
    monkeypatch.setattr(protocol.os, "waitpid", lambda _pid, _flags: kernel.answer)
    near, far = socket.socketpair()
    with near, far:
        near.setblocking(False)
        far.setblocking(False)
        process = SimpleNamespace(pid=7, returncode=None, send_signal=lambda _signal: None)
        yield SimpleNamespace(kernel=kernel, process=process, near=near, far=far,
                              run=protocol._UserRun(process, Path("/")))


def test_a_signal_that_was_sent_confirms_nothing(stopping):
    stopping.far.send(b"P\n")
    assert stopping.run.listen(stopping.near) is None
    stopping.run.stand_or_go()
    stopping.run.confirm(stopping.near)
    with pytest.raises(BlockingIOError):
        stopping.far.recv(10)
    stopping.kernel.answer = (7, signal.SIGSTOP << 8 | 0x7F)
    stopping.run.confirm(stopping.near)
    stopping.run.confirm(stopping.near)
    assert stopping.far.recv(10) == b"S\n"


def test_an_emulator_that_ended_instead_of_stopping_keeps_its_exit_code(stopping):
    stopping.far.send(b"P\n")
    stopping.run.listen(stopping.near)
    stopping.run.stand_or_go()
    stopping.kernel.answer = (7, 3 << 8)
    stopping.run.confirm(stopping.near)
    assert stopping.process.returncode == 3
    with pytest.raises(BlockingIOError):
        stopping.far.recv(10)


@pytest.fixture
def held_run(monkeypatch):
    """A user's run whose process only notes its signals, on a volume with `free` MiB."""
    signals, free = [], [64]
    monkeypatch.setattr(protocol.os, "statvfs", lambda _path: SimpleNamespace(f_bavail=free[0], f_frsize=2**20))
    run = protocol._UserRun(SimpleNamespace(send_signal=signals.append), Path("/"))
    near, far = socket.socketpair()
    near.setblocking(False)

    def say(line=b"K\n", mebibytes=None):
        if mebibytes is not None:
            free[0] = mebibytes
        far.sendall(line)
        assert run.listen(near) is None
        run.stand_or_go()
        return signals

    yield say
    near.close()
    far.close()


def test_a_full_volume_holds_a_run_until_there_is_room_again(held_run):
    stop, go = signal.SIGSTOP, signal.SIGCONT
    assert held_run(mebibytes=16) == []
    assert held_run(mebibytes=15) == [stop]
    assert held_run(mebibytes=31) == [stop]
    assert held_run(mebibytes=32) == [stop, go]
    assert held_run(mebibytes=31) == [stop, go]


@pytest.mark.parametrize("ends_last", ["pause", "hold"])
def test_the_end_of_one_reason_to_stand_still_does_not_lift_the_other(held_run, ends_last):
    held_run(b"P\n")
    held_run(mebibytes=0)
    first, last = ({"mebibytes": 64}, {"line": b"C\n"})[::1 if ends_last == "pause" else -1]
    assert held_run(**first) == [signal.SIGSTOP]
    assert held_run(**last) == [signal.SIGSTOP, signal.SIGCONT]


# --- the outputs of a user's run -------------------------------------------------------------------

def test_the_clock_is_eight_bytes_and_never_falls(tmp_path):
    stage = folder(tmp_path)
    clock = tmp_path / execution.CLOCK
    assert stage.clock() is None
    clock.write_bytes((7).to_bytes(8, "little"))
    assert stage.clock() == 7
    clock.write_bytes(b"")
    assert stage.clock() == 7
    clock.write_bytes((5).to_bytes(8, "little"))
    assert stage.clock() == 7
    clock.write_bytes(protocol.LONGEST_NS.to_bytes(8, "little"))
    assert stage.clock() == protocol.LONGEST_NS


@pytest.mark.parametrize("data", [(101).to_bytes(8, "little"), (50).to_bytes(9, "little"), b"\xff" * 8, b"1234567"])
def test_a_clock_that_cannot_be_is_no_new_reading(tmp_path, data):
    stage = folder(tmp_path)
    stage.end_ns = 100
    clock = tmp_path / execution.CLOCK
    clock.write_bytes((40).to_bytes(8, "little"))
    assert stage.clock() == 40
    clock.write_bytes(data)
    assert stage.clock() == 40
    clock.write_bytes((100).to_bytes(8, "little"))
    assert stage.clock() == 100


def test_a_run_bounds_its_clock_by_its_own_end(users_run):
    users_run("steps", Allowance())
    assert users_run.staged.end_ns == LONG_NS


@pytest.mark.parametrize("answer", [
    {"ended": "memory"}, {"exit": 0, "ended": "memory"}, {"exit": 1, "ended": "memory"},
    {"exit": None, "ended": "memory", "more": 1}, {"exit": "1", "ended": "output-limit"},
    {"exit": 0, "ended": "old-image"}, {"exit": True, "ended": "old-image"}, {"ended": ["memory"], "exit": None},
])
def test_an_answer_that_is_not_whole_gives_no_reason(tmp_path, answer):
    near, far = socket.socketpair()
    with near, far:
        far.sendall(protocol.encode(answer))
        attendance = execution._Attendance(folder(tmp_path), 100, Allowance(), "engine", realtime=False)
        assert execution._attended_run(near, list, bytearray(), attendance) == answer


@pytest.fixture(params=["service", "local"])
def run_folder(request, tmp_path, volume, stub):
    """The folder of a run on the volume of a service, and that of a local container."""
    if request.param == "local":
        yield folder(tmp_path)
    else:
        with backend_for(volume, stub("complete")).stage(RUN, folder(volume)) as staged:
            yield staged


def test_forgotten_bytes_give_their_room_back_and_later_ones_stay(run_folder):
    staged, page = run_folder, os.sysconf("SC_PAGE_SIZE")
    staged.create("uart.log", b"a" * 8 * page + b"later")
    for offset in range(100, 8 * page + 1, page // 3):
        staged.forget("uart.log", offset)
    staged.forget("uart.log", 8 * page)
    info = staged.stat("uart.log")
    assert info.st_size == 8 * page + 5
    assert info.st_blocks * 512 <= page
    with staged.open("uart.log") as source:
        source.seek(8 * page)
        assert source.read() == b"later"


def test_forgotten_bytes_stay_where_a_file_system_cannot_free_them(tmp_path, monkeypatch):
    def refuse(_descriptor, _length):
        raise OSError(errno.ENOTSUP, "not supported")

    monkeypatch.setattr(execution, "_punch_hole", refuse)
    stage = folder(tmp_path)
    stage.create("uart.log", b"a" * 100_000)
    stage.forget("uart.log", 100_000)
    with stage.open("uart.log") as source:
        assert source.read() == b"a" * 100_000


def test_forgetting_follows_no_link(volume, stub, tmp_path):
    (tmp_path / "outside").write_bytes(b"secret")
    with backend_for(volume, stub("complete")).stage(RUN, folder(volume)) as staged:
        (staged.path.with_name(".new-" + RUN) / "uart.log").symlink_to(tmp_path / "outside")
        with pytest.raises(OSError):
            staged.forget("uart.log", 6)
    assert (tmp_path / "outside").read_bytes() == b"secret"
