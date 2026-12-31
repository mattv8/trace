"""The run's connection ends only after the container is clean; leftovers never survive a start or a stage.

A flood cannot hold off the deadline; PID 1 stops every process before it
answers; a takeover or leftover cannot be used; the worker blocks a new connection while an earlier run may live.
"""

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
from types import SimpleNamespace

import pytest
from firmware_fakes import (
    cleanup_folders,  # noqa: F401 - pytest discovers the autouse fixture
    folder,
)
from firmware_stub import ROOT, STUB, start_service

from tracecad.firmware import emulator_service as protocol
from tracecad.firmware import execution

LINUX = sys.platform == "linux"
RUN = "b" * 32
ON_LINUX = pytest.mark.skipif(not LINUX, reason="needs Linux: /proc and parent-death signals")


@pytest.fixture
def volume():
    path = Path(tempfile.mkdtemp(prefix="hd-"))
    path.chmod(0o700)
    yield path
    for entry in (path, path.with_name(path.name + "-store")):
        subprocess.run(["chmod", "-R", "u+rwx", str(entry)], check=False, capture_output=True)
        shutil.rmtree(entry, ignore_errors=True)


@pytest.fixture
def stub(tmp_path):
    pidfile = tmp_path / "pid"

    def make(mode):
        path = tmp_path / f"qemu-{mode}"
        path.write_text(STUB.format(python=sys.executable, mode=mode, pidfile=str(pidfile)))
        path.chmod(0o755)
        return path

    make.pidfile = pidfile
    return make


def store_of(volume: Path) -> Path:
    return volume.with_name(volume.name + "-store")


def backend_of(volume: Path, binary: Path) -> execution.ServiceBackend:
    return execution.ServiceBackend(execution.places([volume])[0], binary, store_of(volume))


def stage_inputs(volume: Path, run: str = RUN) -> Path:
    staged = volume / run
    staged.mkdir(mode=0o700)
    for name in ("flash.bin", "efuse.bin", "lab.script"):
        (staged / name).write_bytes(b"data")
    return staged


def unconfirmed(volume: Path) -> Path:
    return store_of(volume) / "firmware-workers" / "service.unconfirmed"


def run_request(end_ns: int = 100) -> dict:
    return {"schema": protocol.SCHEMA, "run": RUN, "emulator": protocol.EMULATOR, "chip": protocol.CHIP,
            "params": {"end_ns": end_ns}}


class Listener:
    """A socket that answers pings and claims with the given lines, counting connections; it may be a takeover."""

    def __init__(self, path: Path, digest: str, claims: bytes | None = None):
        self.path, self.digest, self.claims = path, digest, claims
        self.count = 0
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(path))
        self.server.listen(8)
        self.held = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            self.count += 1
            self.held.append(connection)
            try:
                connection.settimeout(2)
                line = protocol.read_line(connection, 2)
                if protocol.decode(line).get("ping") is True:
                    protocol.encode({})
                    connection.sendall(protocol.encode({"ready": True, "supports": [
                        {"emulator": protocol.EMULATOR, "chip": protocol.CHIP, "sha256": self.digest}]}))
                elif self.claims is not None:
                    connection.sendall(self.claims)
            except (OSError, ValueError):
                pass

    def close(self):
        self.server.close()
        for connection in self.held:
            connection.close()


# --- 1. a flood cannot hold off the run's deadline ------------------------------------------------

def test_a_flood_of_connections_cannot_hold_off_the_run_deadline(volume, stub):
    server = protocol.Service(volume, stub("hang"), run_seconds=1)
    server.open()
    stage_inputs(volume)
    thread = threading.Thread(target=server.serve, daemon=True)
    thread.start()
    stop = threading.Event()

    def flood():
        while not stop.is_set():
            try:
                connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                connection.settimeout(0.2)
                connection.connect(str(volume / protocol.SOCKET))
                connection.close()
            except OSError:
                pass

    floods = [threading.Thread(target=flood, daemon=True) for _ in range(3)]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(8)
            connection.connect(str(volume / protocol.SOCKET))
            connection.sendall(protocol.encode(run_request()))
            # Queue the run request first so the flood cannot fill the listen backlog before it connects.
            for item in floods:
                item.start()
            answer = protocol.decode(protocol.read_line(connection, 8))
            assert answer.get("accepted") is True, answer
            started = time.monotonic()
            assert protocol.decode(protocol.read_line(connection, 8)) == {"exit": None, "ended": "timeout"}
            assert time.monotonic() - started < 5
    finally:
        stop.set()
        thread.join(timeout=10)


# --- 2. PID 1 stops everything before it answers --------------------------------------------------

def test_stopping_a_run_stops_its_child_and_records_the_exit_status(tmp_path):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    assert protocol.stop_container_processes(child) is True
    assert child.returncode is not None and child.returncode != 0


def test_outside_pid_one_the_stop_does_not_signal_other_processes(monkeypatch):
    calls = []
    monkeypatch.setattr(protocol.os, "kill", lambda pid, sig: calls.append(pid))
    assert protocol.stop_container_processes(None) is True
    assert calls == []


# --- 3. undumpable PID 1 is checked ---------------------------------------------------------------

@ON_LINUX
def test_pid_one_must_be_undumpable_or_it_refuses_to_serve(monkeypatch):
    monkeypatch.setattr(protocol, "_prctl", lambda option, value=0: 1 if option == protocol._PR_GET_DUMPABLE else 0)
    monkeypatch.setattr(protocol.os, "getpid", lambda: 1)
    assert protocol._harden() is False


@ON_LINUX
def test_harden_makes_the_process_undumpable():
    code = ("import sys; from tracecad.firmware import emulator_service as p; p._harden(); "
            "print(p._prctl(p._PR_GET_DUMPABLE, 0))")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                            env={**os.environ, "PYTHONPATH": str(ROOT)}, timeout=30, check=True)
    assert result.stdout.strip() == "0"


# --- 4. leftovers at start and at stage ----------------------------------------------------------

LEFTOVERS = ["control_dir", "control_file", "dir_000", "dir_500", "nested", "fifo", "symlink", "root_000"]
NEEDS_LINUX = {"dir_000", "dir_500", "root_000"}


def plant(volume: Path, kind: str, outside: Path) -> None:
    if kind == "control_dir":
        (volume / protocol.SOCKET).mkdir()
        (volume / protocol.SOCKET / "inside").write_text("x")
    elif kind == "control_file":
        (volume / protocol.SOCKET).write_text("x")
    elif kind == "dir_000":
        (volume / "locked").mkdir()
        (volume / "locked" / "inside").write_text("x")
        (volume / "locked").chmod(0)
    elif kind == "dir_500":
        (volume / "readonly").mkdir()
        (volume / "readonly" / "inside").write_text("x")
        (volume / "readonly").chmod(0o500)
    elif kind == "nested":
        deep = volume
        for level in range(60):
            deep = deep / f"d{level}"
            deep.mkdir()
        (deep / "bottom").write_text("x")
    elif kind == "fifo":
        os.mkfifo(volume / "pipe")
    elif kind == "symlink":
        (volume / "link").symlink_to(outside)
    elif kind == "root_000":
        volume.chmod(0)


@pytest.mark.parametrize("kind", LEFTOVERS)
def test_a_service_starts_whatever_was_left_behind(volume, stub, kind, tmp_path):
    if kind in NEEDS_LINUX and not LINUX:
        pytest.skip("needs Linux")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x")
    plant(volume, kind, outside)
    service = protocol.Service(volume, stub("complete"))
    service.open()
    try:
        assert (volume / protocol.SOCKET).is_socket()
        assert (outside / "keep").read_text() == "x"
    finally:
        service.listener.close()


def test_a_starting_service_leaves_the_outputs_the_worker_is_still_reading(volume, stub):
    outputs = volume / RUN
    outputs.mkdir()
    (outputs / "tap.txt").write_text("trace\n")
    service = protocol.Service(volume, stub("complete"))
    service.open()
    try:
        assert (outputs / "tap.txt").read_text() == "trace\n"
    finally:
        service.listener.close()


def test_a_service_clears_a_volume_too_full_to_start_in(volume, stub, monkeypatch):
    (volume / "filler").write_text("x")

    class Socket(socket.socket):
        def bind(self, address):
            if (volume / "filler").exists():
                raise OSError("no space left on device")
            super().bind(address)

    monkeypatch.setattr(protocol.socket, "socket", Socket)
    service = protocol.Service(volume, stub("complete"))
    service.open()
    try:
        assert os.listdir(volume) == [protocol.SOCKET]
    finally:
        service.listener.close()


@pytest.mark.parametrize("kind", ["control_file", "control_dir", "nested", "fifo", "symlink", "dir_000", "dir_500"])
def test_a_stage_removes_every_leftover(volume, stub, kind, tmp_path):
    if kind in NEEDS_LINUX and not LINUX:
        pytest.skip("needs Linux")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x")
    plant(volume, kind, outside)
    with backend_of(volume, stub("complete")).stage(RUN, folder(volume)):
        assert os.listdir(volume) == [".new-" + RUN]
    assert (outside / "keep").read_text() == "x"


def test_a_stage_keeps_a_live_socket(volume, stub):
    binary = stub("complete")
    listener = Listener(volume / protocol.SOCKET, protocol.digest_file(binary))
    try:
        with backend_of(volume, binary).stage(RUN, folder(volume)):
            assert sorted(os.listdir(volume)) == sorted([protocol.SOCKET, ".new-" + RUN])
    finally:
        listener.close()


@ON_LINUX
def test_a_failing_entry_does_not_stop_the_others(volume, stub, monkeypatch):
    (volume / "bad").mkdir()
    (volume / "good").mkdir()
    (volume / "good" / "inside").write_text("x")
    real_rmdir = os.rmdir

    def refuse_bad(name, *args, **kwargs):
        if name == "bad":
            raise PermissionError(name)
        return real_rmdir(name, *args, **kwargs)

    monkeypatch.setattr(protocol.os, "rmdir", refuse_bad)
    descriptor = os.open(volume, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert protocol.clear_entries(descriptor) is False
    finally:
        os.close(descriptor)
    assert sorted(os.listdir(volume)) == ["bad"]


# --- 5 and 6. the worker's unconfirmed-run file -----------------------------------------------------

def test_ready_does_not_even_connect_while_an_earlier_run_may_live(volume, stub):
    binary = stub("complete")
    listener = Listener(volume / protocol.SOCKET, protocol.digest_file(binary))
    try:
        unconfirmed(volume).parent.mkdir(parents=True, exist_ok=True)
        unconfirmed(volume).write_text("")
        assert backend_of(volume, binary).ready() is False
        assert listener.count == 0
    finally:
        listener.close()


@pytest.mark.parametrize("age", [-3600, 0, 10**7])
def test_the_wait_ignores_the_files_own_time(volume, stub, monkeypatch, age):
    """A replacement worker waits the whole time from when it first sees the file, whatever the system clock says."""
    clock = [1000.0]
    binary = stub("complete")
    listener = Listener(volume / protocol.SOCKET, protocol.digest_file(binary))
    try:
        unconfirmed(volume).parent.mkdir(parents=True, exist_ok=True)
        unconfirmed(volume).write_text("")
        stamp = time.time() - age
        os.utime(unconfirmed(volume), (stamp, stamp))
        backend = backend_of(volume, binary)
        monkeypatch.setattr(execution, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=time.sleep))
        assert backend.ready() is False
        clock[0] += execution.UNCONFIRMED_SECONDS - 1
        assert backend.ready() is False
        assert listener.count == 0
        clock[0] += 1
        assert backend.ready() is True
        assert not unconfirmed(volume).exists()
    finally:
        listener.close()


def test_the_file_is_written_before_the_run_is_published_and_removed_at_end_of_file(volume, stub):
    binary = stub("complete")
    service = start_service(volume, binary)
    seen = []
    try:
        backend = backend_of(volume, binary)
        assert backend.ready() is True
        with backend.stage(RUN, folder(volume)) as staged:
            staged.create("flash.bin", b"data")
            staged.create("efuse.bin", b"data")
            staged.create("lab.script", b"")

            def pump():
                seen.append((unconfirmed(volume).exists(), (volume / RUN).exists()))
                return []

            backend.execute(RUN, staged, 100, pump)
        assert seen and seen[0] == (True, True)
        assert not unconfirmed(volume).exists()
    finally:
        service.kill()
        service.wait(timeout=10)


def fake_answer_server(volume: Path, answers, close_after_answer=True):
    """A stand-in service on the socket: `answers` is the sequence of reply lines for each connection."""
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(volume / protocol.SOCKET))
    listener.listen(4)
    held = []

    def serve():
        for reply in answers:
            connection, _ = listener.accept()
            held.append(connection)
            protocol.read_line(connection, 5)
            for name in ("tap.txt", "lab.events", "uart.log"):
                if (volume / RUN).is_dir():
                    (volume / RUN / name).write_text("trace\n")
            for part in reply:
                if part is not None:
                    connection.sendall(part)
            if close_after_answer:
                connection.close()

    threading.Thread(target=serve, daemon=True).start()
    return listener, held


def run_on(volume: Path, binary: Path, pump=list):
    backend = backend_of(volume, binary)
    stage_cm = backend.stage(RUN, folder(volume))
    staged = stage_cm.__enter__()
    try:
        staged.create("flash.bin", b"data")
        staged.create("efuse.bin", b"data")
        staged.create("lab.script", b"")
        return backend, staged, stage_cm
    except BaseException:
        stage_cm.__exit__(None, None, None)
        raise


def test_no_answer_then_end_of_file_waits_a_second_before_removal(volume, stub, monkeypatch):
    binary = stub("complete")
    accepted = protocol.encode({"accepted": True, "sha256": protocol.digest_file(binary)})
    listener, _ = fake_answer_server(volume, [[accepted, None]])
    try:
        backend, staged, stage_cm = run_on(volume, binary)
        started = time.monotonic()
        try:
            with pytest.raises(ValueError):
                backend.execute(RUN, staged, 100, list)
            assert time.monotonic() - started >= 1
            assert not unconfirmed(volume).exists()
        finally:
            stage_cm.__exit__(None, None, None)
    finally:
        listener.close()


def test_a_refusal_removes_the_file_at_end_of_file(volume, stub):
    binary = stub("complete")
    listener, _ = fake_answer_server(volume, [[protocol.encode({"refused": "invalid"})]])
    try:
        backend, staged, stage_cm = run_on(volume, binary)
        try:
            with pytest.raises(ValueError, match="refused"):
                backend.execute(RUN, staged, 100, list)
            assert not unconfirmed(volume).exists()
        finally:
            stage_cm.__exit__(None, None, None)
    finally:
        listener.close()


def test_a_connection_not_at_end_of_file_in_time_keeps_the_file(volume, stub, monkeypatch):
    binary = stub("complete")
    accepted = protocol.encode({"accepted": True, "sha256": protocol.digest_file(binary)})
    listener, held = fake_answer_server(volume, [[accepted, protocol.encode({"exit": 0, "ended": "complete"})]],
                                        close_after_answer=False)
    monkeypatch.setattr(execution, "_DRAIN_SECONDS", 0.5)
    try:
        backend, staged, stage_cm = run_on(volume, binary)
        try:
            assert backend.execute(RUN, staged, 100, list).startswith("emulator:")
            assert unconfirmed(volume).exists()
        finally:
            stage_cm.__exit__(None, None, None)
    finally:
        for connection in held:
            connection.close()
        listener.close()


@ON_LINUX
def test_sigterm_settles_within_its_own_bound(volume, stub, monkeypatch):
    binary = stub("complete")
    accepted = protocol.encode({"accepted": True, "sha256": protocol.digest_file(binary)})
    listener, held = fake_answer_server(volume, [[accepted]], close_after_answer=False)
    monkeypatch.setattr(execution, "_TERM_DRAIN_SECONDS", 0.5)

    def terminate(_signum, _frame):
        raise SystemExit(143)

    previous = signal.signal(signal.SIGALRM, terminate)
    try:
        backend, staged, stage_cm = run_on(volume, binary)
        started = time.monotonic()
        try:
            signal.setitimer(signal.ITIMER_REAL, 0.5)
            with pytest.raises(SystemExit):
                backend.execute(RUN, staged, 100, list)
            assert time.monotonic() - started < 3
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            stage_cm.__exit__(None, None, None)
    finally:
        signal.signal(signal.SIGALRM, previous)
        for connection in held:
            connection.close()
        listener.close()


# --- processes: a killed worker, a takeover, a service killed mid-run ---------------------------

def fork_run(volume: Path, binary: Path, started: Path):
    """A worker process that starts a run and then blocks inside the pump."""
    pid = os.fork()
    if pid == 0:
        try:
            backend, staged, _ = run_on(volume, binary)
            started.write_text("x")

            def block():
                time.sleep(60)
                return []

            backend.execute(RUN, staged, 100, block)
        finally:
            os._exit(0)
    return pid


@ON_LINUX
def test_a_killed_worker_blocks_the_next_one_until_the_earlier_run_is_surely_over(volume, stub, monkeypatch,
                                                                                  tmp_path):
    monkeypatch.setattr(execution, "UNCONFIRMED_SECONDS", 2)
    binary = stub("hang")
    service = start_service(volume, binary)
    started = tmp_path / "started"
    pid = fork_run(volume, binary, started)
    try:
        deadline = time.monotonic() + 10
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.2)
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        pid = None
        assert service.wait(timeout=10) == 0
        restarted = start_service(volume, binary)
        try:
            replacement = backend_of(volume, binary)
            assert replacement.ready() is False
            time.sleep(2.2)
            assert replacement.ready() is True
        finally:
            restarted.kill()
            restarted.wait(timeout=10)
    finally:
        if pid is not None:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        if service.poll() is None:
            service.kill()


@ON_LINUX
def test_a_takeover_left_by_an_earlier_run_is_never_used(volume, stub):
    binary = stub("complete")
    unconfirmed(volume).parent.mkdir(parents=True, exist_ok=True)
    unconfirmed(volume).write_text("")
    takeover = Listener(volume / protocol.SOCKET, protocol.digest_file(binary),
                        claims=protocol.encode({"exit": 0, "ended": "complete"}))
    try:
        assert backend_of(volume, binary).ready() is False
        assert takeover.count == 0
    finally:
        takeover.close()


@ON_LINUX
def test_a_service_killed_mid_run_is_ready_again_after_about_a_second(volume, stub, tmp_path):
    binary = stub("hang")
    service = start_service(volume, binary)
    backend = backend_of(volume, binary)
    assert backend.ready() is True
    stage_cm = backend.stage(RUN, folder(volume))
    staged = stage_cm.__enter__()
    try:
        staged.create("flash.bin", b"data")
        staged.create("efuse.bin", b"data")
        staged.create("lab.script", b"")
        killer = threading.Timer(0.5, service.kill)
        killer.start()
        started = time.monotonic()
        with pytest.raises(ValueError):
            backend.execute(RUN, staged, 100, list)
        killer.join()
        service.wait(timeout=10)
        restarted = start_service(volume, binary)
        try:
            began = time.monotonic()
            assert backend.ready() is True
            assert time.monotonic() - began < 1
            assert time.monotonic() - started < 10
        finally:
            restarted.kill()
            restarted.wait(timeout=10)
    finally:
        stage_cm.__exit__(None, None, None)
        if service.poll() is None:
            service.kill()


@ON_LINUX
def test_a_worker_sigterm_mid_run_settles_quickly_and_leaves_no_block_after_the_restart(volume, stub, tmp_path):
    binary = stub("hang")
    service = start_service(volume, binary)
    started = tmp_path / "started"
    pid = os.fork()
    if pid == 0:
        try:
            backend, staged, _ = run_on(volume, binary)
            started.write_text("x")

            def terminate(_signum, _frame):
                raise SystemExit(143)

            signal.signal(signal.SIGTERM, terminate)
            backend.execute(RUN, staged, 100, list)
        finally:
            os._exit(0)
    try:
        deadline = time.monotonic() + 10
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.2)
        sent = time.monotonic()
        os.kill(pid, signal.SIGTERM)
        _, status = os.waitpid(pid, 0)
        pid = None
        assert os.WIFEXITED(status)
        assert time.monotonic() - sent < 8
        assert not unconfirmed(volume).exists()
        assert service.wait(timeout=10) == 0
        restarted = start_service(volume, binary)
        try:
            began = time.monotonic()
            assert backend_of(volume, binary).ready() is True
            assert time.monotonic() - began < 1
        finally:
            restarted.kill()
            restarted.wait(timeout=10)
    finally:
        if pid is not None:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        if service.poll() is None:
            service.kill()


@pytest.mark.parametrize("reply", ["silence", "another-binary", "busy"])
def test_a_run_that_was_sent_blocks_the_next_one_until_end_of_file(volume, stub, monkeypatch, reply):
    """Whatever the service said, only end-of-file proves that nothing of the run is left."""
    binary = stub("complete")
    line = {"silence": None, "another-binary": protocol.encode({"accepted": True, "sha256": "0" * 64}),
            "busy": protocol.encode({"refused": "busy"})}[reply]
    listener, held = fake_answer_server(volume, [[line]], close_after_answer=False)
    monkeypatch.setattr(execution, "_CONNECT_SECONDS", 0.3)
    monkeypatch.setattr(execution, "_DRAIN_SECONDS", 0.3)
    try:
        backend, staged, stage_cm = run_on(volume, binary)
        try:
            with pytest.raises(ValueError):
                backend.execute(RUN, staged, 100, list)
            assert unconfirmed(volume).exists()
            assert not backend.ready()
        finally:
            stage_cm.__exit__(None, None, None)
    finally:
        for connection in held:
            connection.close()
        listener.close()


def test_a_termination_signal_ends_every_process_before_the_stack_unwinds(monkeypatch):
    order = []
    monkeypatch.setattr(protocol.signal, "signal", lambda signum, handler: order.append((signum, handler)))
    monkeypatch.setattr(protocol, "stop_container_processes", lambda child=None: order.append("stopped") or True)
    with pytest.raises(SystemExit):
        protocol._terminate(signal.SIGTERM, None)
    assert order == [(signal.SIGTERM, signal.SIG_IGN), (signal.SIGINT, signal.SIG_IGN), "stopped"]


def test_a_failure_during_a_run_ends_every_process_before_the_connection_closes(volume, stub, monkeypatch):
    service = protocol.Service(volume, stub("complete"))
    service.open()
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.connect(str(volume / protocol.SOCKET))
    client.setblocking(False)
    seen = []

    def stop(_child=None):
        with pytest.raises(BlockingIOError):
            client.recv(1)
        seen.append("open while stopping")
        return True

    def fail(_connection):
        raise MemoryError

    monkeypatch.setattr(protocol, "stop_container_processes", stop)
    monkeypatch.setattr(service, "_handle", fail)
    try:
        with pytest.raises(MemoryError):
            service.serve()
        assert seen == ["open while stopping"]
        assert client.recv(1) == b""
    finally:
        client.close()
        service.listener.close()


def test_a_receive_error_is_not_end_of_file():
    class Broken:
        closed = False

        def shutdown(self, _how):
            pass

        def settimeout(self, _seconds):
            pass

        def recv(self, _size):
            raise OSError("no memory")

    assert execution._drain(Broken(), 1) is False


@pytest.mark.parametrize("outcome", [False, MemoryError()])
def test_a_clean_up_that_fails_or_raises_ends_the_service_with_the_connection_open(monkeypatch, outcome):
    def stop(_child=None):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def stuck():
        raise RuntimeError("process ended here")

    monkeypatch.setattr(protocol, "stop_container_processes", stop)
    monkeypatch.setattr(protocol, "_stuck", stuck)
    with pytest.raises(RuntimeError, match="process ended here"):
        protocol._end_everything()


def test_a_marker_that_cannot_be_checked_blocks_the_service(volume, stub, monkeypatch):
    binary = stub("complete")
    listener = Listener(volume / protocol.SOCKET, protocol.digest_file(binary))
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        if Path(path).name == "service.unconfirmed":
            raise PermissionError(path)
        return real_lstat(path, *args, **kwargs)

    try:
        monkeypatch.setattr(execution.os, "lstat", lstat)
        assert backend_of(volume, binary).ready() is False
        assert listener.count == 0
    finally:
        listener.close()


def test_every_confirmed_end_is_followed_by_the_pause(monkeypatch):
    pauses = []
    monkeypatch.setattr(execution.time, "sleep", pauses.append)
    near, far = socket.socketpair()
    far.close()
    assert execution._drain(near, 1) is True
    assert pauses == [execution._EOF_GRACE_SECONDS]
