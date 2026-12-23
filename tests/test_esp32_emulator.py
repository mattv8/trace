import hashlib
import json
import subprocess
import sys
import threading
import time

import pytest

from tracecad.esp32.emulator import (
    Launch,
    Runtime,
    arguments,
    container_command,
    run,
    start,
)


@pytest.fixture
def workdir(tmp_path):
    (tmp_path / "flash.bin").write_bytes(b"flash")
    (tmp_path / "efuse.bin").write_bytes(b"efuse")
    return tmp_path


def expected(root, *, end=42, seed=1, uart="log", tap=True, gdb=False):
    machine = "esp32" + (f",trace-end-ns={end}" if end is not None else "")
    serial = (f"file:{root}/uart.log" if uart == "log"
              else f"unix:{root}/uart.sock,server=on,wait=off")
    args = ["-machine", machine, "-smp", "2", "-display", "none", "-monitor", "none",
            "-accel", "tcg,tb-size=128", "-icount", "shift=3,align=off,sleep=off", "-seed", str(seed),
            "-rtc", "base=2026-01-01T00:00:00,clock=vm",
            "-drive", f"file={root}/flash.bin,if=mtd,format=raw",
            "-drive", f"file={root}/efuse.bin,if=none,format=raw,id=efuse",
            "-global", "driver=nvram.esp32.efuse,property=drive,value=efuse", "-serial", serial]
    if tap:
        args += ["-chardev", f"file,id=tap,path={root}/tap.txt",
                 "-global", "driver=esp32.gpio,property=tap,value=tap"]
    args += ["-nic", "none"]
    if gdb:
        args += ["-gdb", f"unix:{root}/gdb.sock,server=on,wait=off"]
    return args


@pytest.mark.parametrize("options", [
    {}, {"uart": "socket", "end_ns": None}, {"tap": False}, {"gdb": True}, {"seed": 123},
])
def test_arguments_exact(workdir, options):
    launch = Launch(workdir=workdir, **({"end_ns": 42} | options))
    assert arguments(launch, "/work") == expected(
        "/work", end=launch.end_ns, seed=launch.seed, uart=launch.uart,
        tap=launch.tap, gdb=launch.gdb,
    )


def test_container_command_exact_and_pure(tmp_path):
    root = tmp_path / "not-created"
    launch = Launch(workdir=root, end_ns=42)
    runtime = Runtime(image="trace:local", docker="/usr/bin/docker")
    assert container_command(launch, runtime, "trace-esp32-abc") == [
        "/usr/bin/docker", "run", "--pull", "never", "--network", "none",
        "--name", "trace-esp32-abc", "-v", f"{root}:/work", "trace:local",
        "qemu-system-xtensa", *expected("/work"),
    ]


@pytest.fixture
def docker(workdir):
    path = workdir / "docker-client"
    path.write_text(
        f"#!{sys.executable}\n"
        "import json, os, signal, sys, time\n"
        "from pathlib import Path\n"
        f"root = Path({str(workdir)!r})\n"
        "if sys.argv[1] == 'rm':\n"
        " (root / 'rm.json').write_text(json.dumps({'args': sys.argv[1:], 'env': dict(os.environ)}))\n"
        " if (root / 'rm-hang').exists(): signal.pause()\n"
        " if (root / 'rm-fail').exists(): sys.stderr.buffer.write(b'bad\\xff'); sys.exit(1)\n"
        " sys.exit(0)\n"
        "(root / 'run.json').write_text(json.dumps({'args': sys.argv[1:], 'env': dict(os.environ)}))\n"
        "mode = (root / 'mode').read_text()\n"
        "if mode == 'hold':\n"
        " (root / 'ready.tmp').write_text('ready'); (root / 'ready.tmp').replace(root / 'ready')\n"
        " signal.pause()\n"
        "if mode == 'error': sys.stderr.write('failure'); sys.exit(3)\n"
        "if mode == 'long': sys.stderr.write('a' * 5000 + 'END'); sys.exit(0)\n"
        "if mode == 'mutate': (root / 'efuse.bin').write_bytes(b'changed')\n"
        "if mode == 'mutate': sys.stderr.write('trace-end-ns reached 42\\n')\n"
        "if mode == 'marker': sys.stderr.write('trace-end-ns reached 42\\n')\n"
    )
    path.chmod(0o755)
    return str(path)


@pytest.mark.parametrize(("mode", "status", "code"), [
    ("marker", "ended", 0), ("silent", "exited", 0), ("error", "exited", 3),
])
def test_standin_client_run_and_removal(workdir, docker, monkeypatch, mode, status, code):
    monkeypatch.setenv("DOCKER_HOST", "snapshot")
    monkeypatch.setenv("DO_NOT_PASS_THIS", "secret")
    (workdir / "mode").write_text(mode)
    for name in ("tap.txt", "uart.log", "uart.sock", "gdb.sock", "keep"):
        (workdir / name).write_text("stale")
    result = run(Launch(workdir=workdir, end_ns=42, wall_timeout_s=30.0),
                 Runtime(image="trace:local", docker=docker))
    assert (result.status, result.exit_code) == (status, code)
    assert (workdir / "keep").read_text() == "stale"
    assert all(not (workdir / name).exists() for name in ("tap.txt", "uart.log", "uart.sock", "gdb.sock"))
    removal = json.loads((workdir / "rm.json").read_text())
    invocation = json.loads((workdir / "run.json").read_text())
    assert invocation["args"] == container_command(
        Launch(workdir=workdir, end_ns=42, wall_timeout_s=30.0),
        Runtime(image="trace:local", docker=docker), removal["args"][2],
    )[1:]
    assert invocation["env"]["DOCKER_HOST"] == "snapshot"
    assert "DO_NOT_PASS_THIS" not in invocation["env"]
    assert removal["args"][:2] == ["rm", "-f"]
    assert removal["args"][2].startswith("trace-esp32-")
    assert removal["env"]["DOCKER_HOST"] == "snapshot"
    assert "DO_NOT_PASS_THIS" not in removal["env"]


def test_stderr_tail_and_failed_cleanup(workdir, docker):
    (workdir / "mode").write_text("long")
    (workdir / "rm-fail").write_text("1")
    outcome = run(Launch(workdir=workdir, end_ns=42, wall_timeout_s=30.0),
                  Runtime(image="trace:local", docker=docker))
    assert outcome.status == "exited"
    assert outcome.stderr_tail == "a" * 3997 + "END"
    assert "\ufffd" in outcome.cleanup_error
    assert len(outcome.cleanup_error) <= 500


def test_standin_running_client_is_cancelled_and_removed(workdir, docker):
    (workdir / "mode").write_text("hold")
    with start(Launch(workdir=workdir, end_ns=42, wall_timeout_s=30.0),
               Runtime(image="trace:local", docker=docker)) as session:
        deadline = time.monotonic() + 10
        while not (workdir / "ready").exists():
            assert time.monotonic() < deadline
            threading.Event().wait(0.01)
        session.kill()
        result = session.wait()
    assert result.status == "exited" and result.exit_code != 0
    assert (workdir / "rm.json").exists()


class FakeProcess:
    def __init__(self, code=0):
        self.returncode = code

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


class SyncThread:
    def __init__(self, *args, target=None, **kwargs):
        self.target = target

    def start(self):
        self.target()

    def join(self, *args, **kwargs):
        pass

    def is_alive(self):
        return False


def test_round2_start_failure_attaches_removal_failure(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess())
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 1))
    monkeypatch.setattr(emulator.threading.Thread, "start",
                        lambda self: (_ for _ in ()).throw(RuntimeError("start failed")))
    with pytest.raises(RuntimeError, match="start failed") as error:
        start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    assert any("cleanup" in note.lower() for note in getattr(error.value, "__notes__", []))


def test_start_failure_after_supervisor_finishes_does_not_remove_twice(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    class FinishesThenRaises(SyncThread):
        def start(self):
            self.target()
            raise RuntimeError("start failed")

    removals = []
    monkeypatch.setattr(emulator.threading, "Thread", FinishesThenRaises)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess())
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: (
        removals.append(args) or subprocess.CompletedProcess(args, 0)
    ))
    with pytest.raises(RuntimeError, match="start failed"):
        start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    assert len(removals) == 1


@pytest.mark.parametrize("failure", [OSError, KeyboardInterrupt])
def test_round2_removal_and_spool_close_follow_client_stop_failure(workdir, monkeypatch, failure):
    from tracecad.esp32 import emulator

    class BrokenProcess:
        def poll(self):
            return None

        def kill(self):
            raise failure("kill failed")

        def wait(self, timeout=None):
            raise OSError("wait failed")

    removals = []
    files = []
    temporary_file = emulator.tempfile.TemporaryFile

    def spool():
        file = temporary_file()
        files.append(file)
        return file

    monkeypatch.setattr(emulator.tempfile, "TemporaryFile", spool)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: BrokenProcess())
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: (
        removals.append(args) or subprocess.CompletedProcess(args, 0)
    ))
    with start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local")) as session:
        session.kill()
        result = session.wait()
    assert removals and removals[0][1:3] == ["rm", "-f"]
    assert files[0].closed
    assert "kill failed" in result.cleanup_error and "wait failed" in result.cleanup_error


def test_cleanup_collects_each_failure_with_bounded_diagnostics(workdir, monkeypatch):
    class Broken:
        def poll(self):
            return None

        def kill(self):
            raise OSError("x" * 2000)

        def wait(self, timeout=None):
            raise OSError("wait detail")

    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: Broken())
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 1))
    with start(Launch(workdir=workdir, end_ns=42, wall_timeout_s=30.0),
               Runtime(image="trace:local")) as session:
        session.kill()
        result = session.wait()
    assert len(result.cleanup_error) <= 500
    assert all(word in result.cleanup_error for word in ("kill failed", "wait failed", "Docker cleanup"))


def test_round2_exit_observed_after_deadline_is_exited(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    times = iter([0.0])
    monkeypatch.setattr(emulator.time, "monotonic", lambda: next(times, 2.0))
    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess())
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0))
    outcome = run(Launch(workdir=workdir, end_ns=42, wall_timeout_s=1.0), Runtime(image="trace:local"))
    assert outcome.status == "exited" and outcome.exit_code == 0


def test_local_runtime_removed():
    with pytest.raises(ValueError):
        Runtime(kind="local", binary="qemu")


@pytest.mark.parametrize("bad", [
    {"end_ns": 0}, {"end_ns": 60_000_000_001}, {"end_ns": True},
    {"seed": -1}, {"seed": 2**31}, {"seed": True},
    {"wall_timeout_s": 0.5}, {"wall_timeout_s": 901.0}, {"wall_timeout_s": True},
    {"uart": "invalid"}, {"tap": 1}, {"gdb": 1}, {"end_ns": None},
])
def test_invalid_launch_never_starts(workdir, monkeypatch, bad):
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("started"))
    with pytest.raises(ValueError):
        launch = Launch(workdir=workdir, **({"end_ns": 42} | bad))
        start(launch, Runtime(image="trace:local"))


@pytest.mark.parametrize("faults", ["t=1:brownout;t=2:brownout", "t=1:ap=off", "t=1:ap=on"])
def test_a_schedule_the_emulator_cannot_run_is_refused_before_anything_starts(workdir, monkeypatch, faults):
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("started"))
    with pytest.raises(ValueError):
        Launch(workdir=workdir, end_ns=42, faults=faults)


@pytest.mark.parametrize("image", ["", "UPPER", "registry:123/name", "x@sha256:abc", "-evil"])
def test_invalid_images(image):
    with pytest.raises(ValueError):
        Runtime(image=image)


@pytest.mark.parametrize("invalid", ["missing_dir", "symlink_dir", "missing_file", "empty",
                                    "symlink_file", "comma", "colon", "control", "c1_control"])
def test_invalid_paths_never_start(workdir, monkeypatch, invalid):
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("started"))
    root = workdir
    if invalid == "missing_dir":
        root = workdir / "missing"
    elif invalid == "symlink_dir":
        root = workdir / "link"
        root.symlink_to(workdir, target_is_directory=True)
    elif invalid == "missing_file":
        (root / "flash.bin").unlink()
    elif invalid == "empty":
        (root / "flash.bin").write_bytes(b"")
    elif invalid == "symlink_file":
        (root / "flash.bin").unlink()
        (root / "flash.bin").symlink_to(root / "efuse.bin")
    else:
        root = workdir / {"comma": "a,b", "colon": "a:b", "control": "a\nb",
                          "c1_control": "a\x85b"}[invalid]
        root.mkdir()
        (root / "flash.bin").write_bytes(b"x")
        (root / "efuse.bin").write_bytes(b"x")
    with pytest.raises(ValueError):
        start(Launch(workdir=root, end_ns=1), Runtime(image="trace:local"))


@pytest.mark.parametrize(("message", "status"), [
    (b"", "exited"), (b"trace-end-ns reached 41\n", "exited"),
    (b"prefix\rtrace-end-ns reached 42\n", "exited"), (b"trace-end-ns reached 42\n", "ended"),
])
def test_exact_bound_marker(workdir, monkeypatch, message, status):
    from tracecad.esp32 import emulator

    def popen(*args, **kwargs):
        kwargs["stderr"].write(message)
        return FakeProcess()

    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0))
    result = run(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    assert result.status == status


def test_cancellation_during_cleanup_is_not_complete(workdir, monkeypatch):
    entered = threading.Event()
    release = threading.Event()

    class Process(FakeProcess):
        def wait(self, timeout=None):
            entered.set()
            assert release.wait(10)
            return 0

    def popen(*args, **kwargs):
        kwargs["stderr"].write(b"trace-end-ns reached 42\n")
        return Process()

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0))
    with start(Launch(workdir=workdir, end_ns=42, wall_timeout_s=30.0),
               Runtime(image="trace:local")) as session:
        assert entered.wait(10)
        session._cancel.set()
        release.set()
        assert session.wait().status == "exited"


def test_cleanup_retry_and_caller_exception_note(workdir, docker):
    (workdir / "mode").write_text("marker")
    (workdir / "rm-fail").write_text("1")
    with start(Launch(workdir=workdir, end_ns=42, wall_timeout_s=30.0),
               Runtime(image="trace:local", docker=docker)) as session:
        result = session.wait()
        assert result.status == "exited" and result.cleanup_error
        (workdir / "rm-fail").unlink()
        assert session.cleanup() is None
        assert result.cleanup_error
    (workdir / "rm-fail").write_text("1")
    with (pytest.raises(LookupError) as error,
          start(Launch(workdir=workdir, end_ns=42, wall_timeout_s=30.0),
                Runtime(image="trace:local", docker=docker))):
        raise LookupError("caller")
    assert any("cleanup" in note.lower() for note in error.value.__notes__)


def test_deadline_running_client_is_timed_out_without_sleep(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    times = iter([0.0])
    process = FakeProcess(code=None)
    monkeypatch.setattr(emulator.time, "monotonic", lambda: next(times, 2.0))
    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0))
    outcome = run(Launch(workdir=workdir, end_ns=42, wall_timeout_s=1.0), Runtime(image="trace:local"))
    assert outcome.status == "timed-out" and process.returncode == -9


def test_client_exiting_between_deadline_check_and_stop_is_exited(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    class Transition(FakeProcess):
        def __init__(self):
            super().__init__(code=0)
            self.calls = 0

        def poll(self):
            self.calls += 1
            return None if self.calls == 1 else 0

    times = iter([0.0])
    process = Transition()
    monkeypatch.setattr(emulator.time, "monotonic", lambda: next(times, 2.0))
    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0))
    result = run(Launch(workdir=workdir, end_ns=42, wall_timeout_s=1.0), Runtime(image="trace:local"))
    assert result.status == "exited" and result.exit_code == 0


def test_unexpected_removal_exception_still_closes_spool(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    files = []
    original = emulator.tempfile.TemporaryFile

    def spool():
        file = original()
        files.append(file)
        return file

    monkeypatch.setattr(emulator.tempfile, "TemporaryFile", spool)
    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess())
    monkeypatch.setattr(emulator, "_remove",
                        lambda *args: (_ for _ in ()).throw(KeyboardInterrupt("removal")))
    outcome = run(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    assert files[0].closed
    assert outcome.status == "exited" and "removal" in outcome.cleanup_error


def test_snapshot_survives_caller_mutation_during_popen(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    launch = Launch(workdir=workdir, end_ns=42, seed=1)
    runtime = Runtime(image="trace:local")
    commands = []

    def popen(args, **kwargs):
        commands.append(args)
        launch.end_ns = 99
        launch.seed = 77
        runtime.image = "other:local"
        kwargs["stderr"].write(b"trace-end-ns reached 42\n")
        return FakeProcess()

    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0))
    outcome = run(launch, runtime)
    assert outcome.status == "ended"
    assert outcome.environment["end_ns"] == 42 and outcome.environment["seed"] == 1
    assert outcome.environment["image"] == "trace:local"
    assert "trace:local" in commands[0]


def test_container_cleanup_uses_same_restricted_environment(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    monkeypatch.setenv("DOCKER_HOST", "initial")
    snapshots = []

    def popen(args, **kwargs):
        snapshots.append(kwargs["env"].copy())
        monkeypatch.setenv("DOCKER_HOST", "changed")
        return FakeProcess()

    def remove(args, **kwargs):
        snapshots.append(kwargs["env"].copy())
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(subprocess, "run", remove)
    run(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    assert snapshots[0] == snapshots[1]
    assert snapshots[1]["DOCKER_HOST"] == "initial"


def test_cleanup_and_spool_reads_are_bounded(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    original = emulator.tempfile.TemporaryFile
    reads = []

    class Tracked:
        def __init__(self):
            self.file = original()

        def __getattr__(self, name):
            return getattr(self.file, name)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.file.close()

        def read(self, size=-1):
            reads.append(size)
            return self.file.read(size)

    def popen(args, **kwargs):
        kwargs["stderr"].write(b"x" * 100_000 + b"END")
        return FakeProcess()

    def remove(args, **kwargs):
        assert kwargs["stdout"] == subprocess.DEVNULL
        kwargs["stderr"].write(b"x" * 100_000 + b"\xffEND")
        return subprocess.CompletedProcess(args, 1)

    monkeypatch.setattr(emulator.tempfile, "TemporaryFile", Tracked)
    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(subprocess, "run", remove)
    result = run(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    assert result.stderr_tail == "x" * 3997 + "END"
    assert result.cleanup_error.endswith("\ufffdEND") and len(result.cleanup_error) <= 500
    assert reads and all(0 <= count <= 65536 for count in reads)


def test_clipped_partial_marker_is_not_completion(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    marker = b"trace-end-ns reached 42\n"
    message = b"prefix" + marker + b"x" * (65536 - len(marker))

    def popen(args, **kwargs):
        kwargs["stderr"].write(message)
        return FakeProcess()

    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0))
    assert run(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local")).status == "exited"


@pytest.mark.parametrize("docker", ["", "  ", "bad\x00name", "bad\nname"])
def test_invalid_docker_executable(docker):
    with pytest.raises(ValueError):
        Runtime(image="trace:local", docker=docker)


def test_cancel_at_publication_boundary_never_ends(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    entered = threading.Event()
    release = threading.Event()
    original = emulator._build_outcome

    def outcome(**kwargs):
        entered.set()
        assert release.wait(10)
        return original(**kwargs)

    def popen(*args, **kwargs):
        kwargs["stderr"].write(b"trace-end-ns reached 42\n")
        return FakeProcess()

    monkeypatch.setattr(emulator, "_build_outcome", outcome)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0))
    session = start(Launch(workdir=workdir, end_ns=42, wall_timeout_s=30.0), Runtime(image="trace:local"))
    try:
        assert entered.wait(10)
        killer = threading.Thread(target=session.kill)
        killer.start()
        assert session._cancel.wait(10)
        release.set()
        killer.join(10)
        assert not killer.is_alive()
        assert session.wait().status == "exited"
    finally:
        release.set()


def test_exit_waits_through_interrupt_until_removal_finishes(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    entered = threading.Event()
    release = threading.Event()
    removed = threading.Event()

    def removal(*args):
        entered.set()
        assert release.wait(10)
        removed.set()

    monkeypatch.setattr(emulator, "_remove", removal)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess())
    session = start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    try:
        assert entered.wait(10)
        assert hasattr(session, "_done")
        actual = session._done

        class InterruptOnce:
            first = True

            def wait(self, *args, **kwargs):
                if self.first:
                    self.first = False
                    release.set()
                    raise KeyboardInterrupt()
                return actual.wait(*args, **kwargs)

            def __getattr__(self, name):
                return getattr(actual, name)

        session._done = InterruptOnce()
        with pytest.raises(KeyboardInterrupt):
            session.__exit__(None, None, None)
        assert removed.is_set() and actual.is_set()
        assert not session._thread.daemon
    finally:
        release.set()


def test_interrupted_start_late_worker_cleans_once(workdir, monkeypatch):
    targets = []
    removals = []

    def start_late(thread):
        targets.append(thread._target)
        raise KeyboardInterrupt()

    monkeypatch.setattr(threading.Thread, "start", start_late)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess())
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: (
        removals.append(args) or subprocess.CompletedProcess(args, 0)
    ))
    with pytest.raises(KeyboardInterrupt):
        start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    targets[0]()
    assert len(removals) == 1


def test_worker_failure_outside_observation_still_publishes(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    removals = []
    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess())
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: (
        removals.append(args) or subprocess.CompletedProcess(args, 0)
    ))
    monkeypatch.setattr(emulator, "_build_outcome",
                        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("private detail")),
                        raising=False)
    with start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local")) as session:
        outcome = session.wait()
    assert outcome.status == "exited"
    assert "supervisor failure" in outcome.cleanup_error.lower()
    assert outcome.cleanup_error == "supervisor failure"
    assert len(removals) == 1


def test_supervisor_failure_never_includes_exception_contents(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    class Broken:
        def poll(self):
            raise RuntimeError("private observation")

        def kill(self):
            pass

        def wait(self, timeout=None):
            raise OSError("private wait")

    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: Broken())
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 1))
    outcome = run(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    assert outcome.cleanup_error == "supervisor failure"
    assert "private" not in outcome.cleanup_error


def test_worker_reap_failure_still_attempts_all_steps(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    removals = []
    files = []
    original = emulator.tempfile.TemporaryFile

    def spool():
        file = original()
        files.append(file)
        return file

    monkeypatch.setattr(emulator.tempfile, "TemporaryFile", spool)
    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    class BrokenWait(FakeProcess):
        def wait(self, timeout=None):
            raise RuntimeError("reap")

    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: BrokenWait())
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: (
        removals.append(args) or subprocess.CompletedProcess(args, 0)
    ))
    with start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local")) as session:
        result = session.wait()
    assert result.status == "exited" and "wait failed" in result.cleanup_error
    assert len(removals) == 1 and files[0].closed


def test_start_reap_failure_preserves_original_and_removes(workdir, monkeypatch):
    removals = []
    monkeypatch.setattr(threading.Thread, "start",
                        lambda self: (_ for _ in ()).throw(ValueError("original")))
    class BrokenWait(FakeProcess):
        def wait(self, timeout=None):
            raise RuntimeError("reap")

    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: BrokenWait())
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: (
        removals.append(args) or subprocess.CompletedProcess(args, 0)
    ))
    with pytest.raises(ValueError, match="original") as error:
        start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    assert len(removals) == 1
    assert any("wait failed" in note for note in error.value.__notes__)


def test_invalid_publication_candidate_still_completes(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess())
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0))
    monkeypatch.setattr(emulator, "_build_outcome", lambda **kwargs: None)
    session = start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    assert session._done.wait(10), "supervisor did not publish completion"
    assert session.wait().status == "exited"
    assert session.wait().cleanup_error == "supervisor failure"


def test_cleanup_retry_only_reaps_when_removal_already_succeeded(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    class WaitOnce(FakeProcess):
        def __init__(self):
            super().__init__()
            self.waits = 0

        def wait(self, timeout=None):
            self.waits += 1
            if self.waits == 1:
                raise OSError("reap failed")
            return 0

    process = WaitOnce()
    removals = []
    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: (
        removals.append(args) or subprocess.CompletedProcess(args, 0)
    ))
    with start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local")) as session:
        assert session.wait().cleanup_error
        assert session.cleanup() is None
    assert process.waits == 2 and len(removals) == 1


def test_cleanup_retry_only_removes_when_reap_succeeded(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    class Counting(FakeProcess):
        waits = 0

        def wait(self, timeout=None):
            self.waits += 1
            return 0

    process = Counting()
    removals = []
    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: (
        removals.append(args) or subprocess.CompletedProcess(args, 1 if len(removals) == 1 else 0)
    ))
    with start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local")) as session:
        assert session.wait().cleanup_error
        assert session.cleanup() is None
    assert process.waits == 1 and len(removals) == 2


def test_hanging_removal_is_bounded(workdir, docker, monkeypatch):
    from tracecad.esp32 import emulator

    monkeypatch.setattr(emulator, "_REMOVE_TIMEOUT_S", 2.0, raising=False)
    (workdir / "mode").write_text("silent")
    (workdir / "rm-hang").write_text("1")
    outcome = run(Launch(workdir=workdir, end_ns=42, wall_timeout_s=30.0),
                  Runtime(image="trace:local", docker=docker))
    assert (workdir / "rm.json").exists()
    assert outcome.status == "exited" and "timeout" in outcome.cleanup_error.lower()


def test_provenance_records_prelaunch_efuse(workdir, docker):
    (workdir / "mode").write_text("mutate")
    result = run(Launch(workdir=workdir, end_ns=42, wall_timeout_s=30.0),
                 Runtime(image="trace:local", docker=docker))
    assert result.environment["efuse_sha256"] == hashlib.sha256(b"efuse").hexdigest()
    assert (workdir / "efuse.bin").read_bytes() == b"changed"


def test_inconsistent_reaped_exit_cannot_claim_completion(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    class Inconsistent(FakeProcess):
        def wait(self, timeout=None):
            return 3

    def popen(*args, **kwargs):
        kwargs["stderr"].write(b"trace-end-ns reached 42\n")
        return Inconsistent()

    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0))
    result = run(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    assert result.status == "exited" and result.exit_code == 3


def test_exit_defers_interrupt_during_cancel_request(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    entered, release = threading.Event(), threading.Event()

    def removal(*args):
        entered.set()
        assert release.wait(10)

    monkeypatch.setattr(emulator, "_remove", removal)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess())
    session = start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    assert entered.wait(10)
    original = session._request_cancel
    attempts = []

    def request():
        attempts.append(1)
        if len(attempts) == 1:
            raise KeyboardInterrupt()
        original()
        release.set()

    monkeypatch.setattr(session, "_request_cancel", request)
    try:
        with pytest.raises(KeyboardInterrupt):
            session.__exit__(None, None, None)
        assert len(attempts) >= 2 and session._done.is_set()
    finally:
        release.set()


def test_cleanup_error_attached_when_wait_interrupted_after_delivery(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    removals = []
    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess())
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: (
        removals.append(args) or subprocess.CompletedProcess(args, 1)
    ))
    session = start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    original = session._lock

    class InterruptAfterDelivery:
        fired = False

        def __enter__(self):
            return original.__enter__()

        def __exit__(self, *args):
            original.__exit__(*args)
            outcome = session._outcome
            delivered = getattr(session, "_delivered", False) or getattr(outcome, "_delivered", False)
            if delivered and not self.fired:
                self.fired = True
                raise KeyboardInterrupt()

    session._lock = InterruptAfterDelivery()
    with pytest.raises(KeyboardInterrupt) as error, session:
        session.wait()
    assert any("cleanup" in note.lower() for note in error.value.__notes__)


def test_outcome_construction_failure_publishes_prebuilt_outcome(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess())
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0))
    monkeypatch.setattr(emulator, "_build_outcome",
                        lambda **kwargs: (_ for _ in ()).throw(RuntimeError("construction")))
    session = start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    session._thread.join(10)
    assert session._done.wait(0.1)
    assert session.wait() is session._fallback
    assert session.wait().status == "exited" and session.wait().cleanup_error


def test_publication_status_failure_still_signals_completion(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    entered, release = threading.Event(), threading.Event()

    class Corrupt(emulator.Outcome):
        def __getattribute__(self, name):
            if name == "status":
                raise RuntimeError("publication")
            return super().__getattribute__(name)

    def build(**kwargs):
        entered.set()
        assert release.wait(10)
        return Corrupt(**kwargs)

    monkeypatch.setattr(emulator, "_build_outcome", build)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess())
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0))
    session = start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    assert entered.wait(10)
    session._cancel.set()
    release.set()
    session._thread.join(10)
    assert session._done.wait(0.1)
    assert session.wait() is session._fallback


def test_fallback_exists_before_client_launch(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    original = emulator.Outcome
    created = []

    def outcome(**kwargs):
        created.append(kwargs)
        return original(**kwargs)

    def popen(*args, **kwargs):
        assert any(item.get("status") == "exited" and item.get("cleanup_error") for item in created)
        return FakeProcess()

    monkeypatch.setattr(emulator, "Outcome", outcome)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0))
    run(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))


def test_published_outcome_value_unchanged_by_delivery_retry_and_exit(workdir, monkeypatch):
    from tracecad.esp32 import emulator

    removals = []
    monkeypatch.setattr(emulator.threading, "Thread", SyncThread)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess())
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: (
        removals.append(args) or subprocess.CompletedProcess(args, 1 if len(removals) == 1 else 0)
    ))
    session = start(Launch(workdir=workdir, end_ns=42), Runtime(image="trace:local"))
    assert session._done.wait(10)
    before = session._outcome.model_copy(deep=True)
    with session:
        result = session.wait()
        assert result == before
        assert session.cleanup() is None
        assert result == before
    assert result == before


def test_a_fault_schedule_without_a_bound_is_refused_at_validation(workdir):
    with pytest.raises(ValueError):
        Launch(workdir=workdir, end_ns=None, uart="socket", faults="t=1:brownout")
