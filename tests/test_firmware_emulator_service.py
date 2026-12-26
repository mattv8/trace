"""The emulator service and the worker's service back end, with real processes and a stand-in QEMU."""

import errno
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from firmware_fakes import folder
from firmware_stub import ROOT, STUB, alive, start_service, wait_for_pid

from tracecad.firmware import emulator_service as protocol
from tracecad.firmware import execution

RUN = "a" * 32
PARTS_TABLE = {"schema": protocol.SCHEMA, "run": RUN, "emulator": "qemu-esp32", "chip": "esp32"}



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
    return execution.ServiceBackend(volume, binary, volume.with_name(volume.name + "-store"))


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


def test_stop_container_processes_is_a_no_op_outside_pid_one():
    assert protocol.stop_container_processes() is True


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
         ("import sys, time; from pathlib import Path; from tracecad.firmware.execution import ServiceBackend;"
          "b = ServiceBackend(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]));"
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
    real_listdir = os.listdir

    def listdir(descriptor):
        names = real_listdir(descriptor)
        (base / "gone").unlink()
        return names

    monkeypatch.setattr(protocol.os, "listdir", listdir)
    descriptor = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
    try:
        protocol.clear_entries(descriptor, older_than=time.time())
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
