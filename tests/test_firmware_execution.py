import errno
import hashlib
import os
import shlex
import signal
import subprocess
import sys
import time
from functools import partial
from pathlib import Path

import pytest
from firmware_fakes import (
    cleanup_folders,  # noqa: F401 - pytest discovers the autouse fixture
    folder,
)

from tracecad.firmware import execution
from tracecad.firmware.execution import DockerBackend, Interlock
from tracecad.sim.allowance import Ended

ROOT = Path(__file__).resolve().parents[1]

IMAGE_ID = "sha256:" + "a" * 64


def _resolved(command):
    """`docker image inspect` answers with the image ID; a container listing of this run finds nothing."""
    return IMAGE_ID + "\n" if command[1] == "image" else ""
CONTAINER = "c" * 64
RUN, STORE = "a" * 32, "b" * 64


def workdir(tmp_path):
    for name in ("flash.bin", "efuse.bin", "lab.script"):
        (tmp_path / name).write_bytes(b"data")
    return folder(tmp_path)


def backend():
    return DockerBackend("trusted:qemu", STORE)


@pytest.mark.parametrize("user", [False, True])
def test_c6_local_launch_keeps_sandbox_clock_and_machine(tmp_path, user):
    build = execution._user_command if user else execution._command
    end = 90_000_000_000 if user else 100
    command = build(tmp_path, IMAGE_ID, end, RUN, STORE, tmp_path / "cid", profile="qemu-esp32c6")
    assert command[command.index("-machine") + 1] == f"esp32c6,trace-end-ns={end}"
    assert command[command.index("-smp") + 1] == "1"
    assert command[command.index("--network") + 1] == "none"
    assert "--read-only" in command and "--memory" in command and "--pids-limit" in command
    assert "qemu-system-xtensa" not in command and "efuse.bin" not in " ".join(command)
    assert "qemu-system-riscv32" in " ".join(command)
    assert "esp32c6_rev0_rom.elf" in " ".join(command)
    assert "driver=esp32c6.gpio,property=lab-clock,value=" + ("/tmp" if user else "/work") + "/lab.clock" in command
    assert ("--ulimit" in command) != user


def test_c6_refuses_unreviewed_options_and_controls():
    for profile in ("qemu-esp32c6,extra=1", "/bin/sh", None):
        with pytest.raises(ValueError):
            execution.qemu_arguments("/work", 100, profile=profile)
    with pytest.raises(ValueError):
        execution.qemu_arguments("/work", 100, profile="qemu-esp32c6", faults="t=50:stall=pro")
    assert execution.valid_command(b"I 2 1\n", profile="qemu-esp32")
    assert not execution.valid_command(b"I 2 1\n", profile="qemu-esp32c6")
    assert not execution.valid_command(b"A 32 100\n", profile="qemu-esp32c6")
    assert not execution.valid_command(b"I 39 1\n", profile="qemu-esp32c6")
    assert not execution.valid_command(b"I 10 1\n", profile="qemu-esp32c6")
    assert not execution.valid_command(b"I 24 1\n", profile="qemu-esp32c6")
    with pytest.raises(ValueError):
        execution.qemu_arguments("/work", 100, profile="qemu-esp32c6", clock="/tmp/other,driver=x")


def test_c6_verifier_checks_both_installed_files_before_launch(tmp_path):
    program = tmp_path / "bin/qemu-system-riscv32"
    program.parent.mkdir()
    program.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    program.chmod(0o755)
    program.with_suffix(".sha256").write_text(hashlib.sha256(program.read_bytes()).hexdigest() + "\n")
    rom = tmp_path / "share/qemu/esp32c6_rev0_rom.elf"
    rom.parent.mkdir(parents=True)
    rom.write_bytes(b"fixture")
    command = execution._command(tmp_path, IMAGE_ID, 100, RUN, STORE, tmp_path / "cid", profile="qemu-esp32c6")
    shell = command[command.index("sh"):]
    shell[2] = shell[2].replace("/opt/qemu", shlex.quote(str(tmp_path))).replace(
        execution.emulator_service.C6_ROM_SHA256, hashlib.sha256(rom.read_bytes()).hexdigest())
    result = subprocess.run(shell, capture_output=True, text=True, check=True)
    assert result.stdout.splitlines()[:4] == ["-bios", str(rom), "-machine", "esp32c6,trace-end-ns=100"]
    for path in (program, rom):
        original = path.read_bytes()
        path.write_bytes(original + b"\n")
        result = subprocess.run(shell, capture_output=True, check=False)
        assert result.returncode and not result.stdout
        path.write_bytes(original)


def test_c6_realtime_is_unsupported():
    with pytest.raises(ValueError):
        execution.user_arguments("/work", 100, profile="qemu-esp32c6", realtime=True)


def test_c6_readiness_fails_closed_on_classic_only_image(monkeypatch):
    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, int(command[1] != "image"), stdout=_resolved(command))

    monkeypatch.setattr(execution.subprocess, "run", run)
    assert backend().ready()
    assert not backend().ready(profile="qemu-esp32c6")


def test_renode_requires_service_backend():
    assert not backend().ready(profile=execution.RENODE_STM32F4)
    with pytest.raises(ValueError, match="STM32F4 requires the emulator service"):
        backend().execute(RUN, None, 100, list, profile=execution.RENODE_STM32F4)


class Process:
    def __init__(self, command, **kwargs):
        self.command = command
        self.stdin = open("/dev/null", "wb", buffering=0)  # noqa: SIM115 - closed by execute
        kwargs["stderr"].write(b"trace-end-ns reached 100\n")
        root = command[command.index("--mount") + 1].split(",")[1].removeprefix("src=")
        for name in ("tap.txt", "lab.events", "uart.log"):
            (Path(root) / name).write_text("test\n")
        Path(command[command.index("--cidfile") + 1]).write_text(CONTAINER + "\n")

    def poll(self):
        return 0

    def wait(self, timeout):
        return 0


def test_command_has_run_identity_labels_and_inner_timeout(tmp_path):
    command = execution._command(tmp_path, IMAGE_ID, 100, RUN, STORE, tmp_path / "cid")
    assert command[command.index("--name") + 1] == "trace-run-" + RUN[:12]
    assert "trace.firmware.run=" + RUN in command
    assert "trace.firmware.store=" + STORE in command
    assert command[command.index("--entrypoint") + 1] == "timeout"
    timeout = command[command.index(IMAGE_ID) + 1:]
    assert timeout[:3] == ["--foreground", "-k", "5"]
    assert int(timeout[3]) > execution._WALL_SECONDS
    assert timeout[4] == "qemu-system-xtensa"


def test_command_carries_at_most_one_valid_scheduled_fault(tmp_path):
    command = execution._command(tmp_path, IMAGE_ID, 100, RUN, STORE, tmp_path / "cid", faults="t=50:stall=pro")
    assert "esp32,trace-end-ns=100,trace-faults=t=50:stall=pro" in command
    with pytest.raises(ValueError):
        execution.qemu_arguments("/work", 100, faults="t=50:stall=pro,extra=1")


def test_qemu_arguments_are_the_same_for_both_back_ends():
    arguments = execution.qemu_arguments("/work", 100)
    assert "file=/work/flash.bin,if=mtd,format=raw" in arguments
    assert "value=/work/lab.script" in " ".join(arguments)
    assert "path=/work/lab.events" in " ".join(arguments)
    assert execution.qemu_arguments("/run/trace-emulator/" + RUN, 100)[1] == "esp32,trace-end-ns=100"


def test_evidence_shows_its_chip_time_unless_the_chip_sleeps_or_has_faults(tmp_path):
    def clocks(**options):
        command = execution._command(tmp_path, IMAGE_ID, 100, RUN, STORE, tmp_path / "cid", **options)
        return [argument for argument in command if "lab-clock" in argument]

    assert clocks() == ["driver=esp32.gpio,property=lab-clock,value=/work/lab.clock"]
    assert clocks(realtime=True) == clocks(faults="t=50:stall=pro") == []


@pytest.mark.parametrize("options", [{}, {"profile": "qemu-esp32c6"}, {"profile": "qemu-esp32c6", "user": True}])
def test_launch_uses_immutable_image_and_sandbox(tmp_path, monkeypatch, options):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=_resolved(command))

    def launch(command, **kwargs):
        commands.append(command)
        return Process(command, **kwargs)

    monkeypatch.setattr(execution.subprocess, "run", run)
    monkeypatch.setattr(execution.subprocess, "Popen", launch)
    launch_options = dict(options)
    if launch_options.pop("user", False):
        launch_options["allowance"] = Goes()
    assert backend().execute(RUN, workdir(tmp_path), 100, list, **launch_options) == IMAGE_ID
    command = commands[1]
    assert command[command.index("--network") + 1] == "none"
    assert command[command.index("--cap-drop") + 1] == "ALL"
    assert "--memory" in command and "--pids-limit" in command
    assert IMAGE_ID in command and "trusted:qemu" not in command
    assert "-i" in command and "-monitor" in command
    if "profile" in options:
        assert command[command.index("-machine") + 1] == "esp32c6,trace-end-ns=100"
    assert [c for c in commands if c[1] == "rm"][-1] == ["docker", "rm", "-f", CONTAINER]


def test_missing_end_marker_is_error(tmp_path, monkeypatch):
    monkeypatch.setattr(execution.subprocess, "run", lambda *a, **kw:
                        subprocess.CompletedProcess(a[0], 0, stdout=_resolved(a[0])))

    class NoMarker(Process):
        def __init__(self, command, **kwargs):
            self.stdin = open("/dev/null", "wb", buffering=0)  # noqa: SIM115 - closed by execute

    monkeypatch.setattr(execution.subprocess, "Popen", NoMarker)
    with pytest.raises(ValueError, match="marker"):
        backend().execute(RUN, workdir(tmp_path), 100, list)


def test_rejects_untrusted_image_id_response(tmp_path, monkeypatch):
    monkeypatch.setattr(execution.subprocess, "run", lambda *a, **kw:
                        subprocess.CompletedProcess(a[0], 0, stdout="not-an-id\n"))
    with pytest.raises(ValueError, match="image"):
        backend().execute(RUN, workdir(tmp_path), 100, list)


@pytest.mark.parametrize("failure", ["exit", "cleanup", "unterminated"])
def test_execution_failures_are_not_success(tmp_path, monkeypatch, failure):
    def run(command, **kwargs):
        code = int(command[1] == "rm" and failure == "cleanup")
        return subprocess.CompletedProcess(command, code, stdout=_resolved(command), stderr="")

    class FailedProcess(Process):
        def __init__(self, command, **kwargs):
            super().__init__(command, **kwargs)
            if failure == "unterminated":
                kwargs["stderr"].seek(0)
                kwargs["stderr"].truncate()
                kwargs["stderr"].write(b"trace-end-ns reached 100")

        def poll(self):
            return int(failure == "exit")

    monkeypatch.setattr(execution.subprocess, "run", run)
    monkeypatch.setattr(execution.subprocess, "Popen", FailedProcess)
    with pytest.raises(ValueError):
        backend().execute(RUN, workdir(tmp_path), 100, list)


def test_short_control_writes_are_retried(tmp_path, monkeypatch):
    writes = []

    class Running(Process):
        def poll(self):
            return 0 if len(writes) >= 2 else None

    monkeypatch.setattr(execution.subprocess, "run", lambda *a, **kw:
                        subprocess.CompletedProcess(a[0], 0, stdout=_resolved(a[0])))
    monkeypatch.setattr(execution.subprocess, "Popen", Running)
    monkeypatch.setattr(execution, "_WALL_SECONDS", 2)
    monkeypatch.setattr(execution.os, "write", lambda fd, data: writes.append(bytes(data)) or min(3, len(data)))
    commands = iter([[b"I 4 1\n"]])
    assert backend().execute(RUN, workdir(tmp_path), 100, lambda: next(commands, [])) == IMAGE_ID
    assert writes == [b"I 4 1\n", b" 1\n"]


def test_timeout_still_removes_container(tmp_path, monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=_resolved(command), stderr="")

    monkeypatch.setattr(execution.subprocess, "run", run)
    monkeypatch.setattr(execution.subprocess, "Popen", Process)
    monkeypatch.setattr(execution, "_WALL_SECONDS", 0)
    with pytest.raises(ValueError, match="timeout"):
        backend().execute(RUN, workdir(tmp_path), 100, list)
    assert [c for c in commands if c[1] == "rm"][-1] == ["docker", "rm", "-f", CONTAINER]


def test_name_in_use_fails_the_launch_and_removes_nothing(tmp_path, monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=_resolved(command), stderr="")

    class Conflict(Process):
        def __init__(self, command, **kwargs):
            self.stdin = open("/dev/null", "wb", buffering=0)  # noqa: SIM115 - closed by execute

        def poll(self):
            return 125

        def wait(self, timeout):
            return 125

    monkeypatch.setattr(execution.subprocess, "run", run)
    monkeypatch.setattr(execution.subprocess, "Popen", Conflict)
    with pytest.raises(ValueError, match="unsuccessfully"):
        backend().execute(RUN, workdir(tmp_path), 100, list)
    assert not [command for command in commands if command[1] == "rm"]


def test_reap_removes_only_containers_with_both_labels(monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        if command[1] == "ps":
            return subprocess.CompletedProcess(command, 0, stdout=CONTAINER + "\n")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(execution.subprocess, "run", run)
    assert backend().reap(RUN) is True
    listing = commands[0]
    assert "label=trace.firmware.run=" + RUN in listing
    assert "label=trace.firmware.store=" + STORE in listing
    assert commands[1] == ["docker", "rm", "-f", CONTAINER]


def test_reap_failure_keeps_the_marker(monkeypatch):
    monkeypatch.setattr(execution.subprocess, "run", lambda command, **kw:
                        subprocess.CompletedProcess(command, 1, stdout="", stderr="down"))
    assert backend().reap(RUN) is False


def test_ready_follows_the_image(monkeypatch):
    monkeypatch.setattr(execution.subprocess, "run", lambda command, **kw:
                        subprocess.CompletedProcess(command, 0, stdout=_resolved(command)))
    assert backend().ready() is True
    monkeypatch.setattr(execution.subprocess, "run", lambda command, **kw:
                        subprocess.CompletedProcess(command, 1, stdout=""))
    assert backend().ready() is False


def test_workdir_must_be_private(tmp_path, monkeypatch):
    monkeypatch.setattr(execution.subprocess, "run", lambda *a, **kw:
                        subprocess.CompletedProcess(a[0], 0, stdout=_resolved(a[0])))
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError, match="directory"):
        backend().execute(RUN, folder(tmp_path), 100, list)


@pytest.mark.parametrize("value", [("a" * 31), ("A" * 32), 1])
def test_run_identity_is_checked(tmp_path, value):
    with pytest.raises(ValueError, match="run identity"):
        backend().execute(value, workdir(tmp_path), 100, list)


def _docker(containers, removed, listing_fails=False):
    """A fake docker: `ps` lists `containers` (a list of IDs), `rm` removes them by ID."""
    def run(command, **kwargs):
        if command[1] == "ps":
            if listing_fails:
                return subprocess.CompletedProcess(command, 1, stdout="", stderr="down")
            return subprocess.CompletedProcess(command, 0, stdout="".join(f"{item}\n" for item in containers))
        if command[1] == "rm":
            removed.append(command[-1])
            if command[-1] in containers:
                containers.remove(command[-1])
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(command, 0, stdout=_resolved(command), stderr="")
    return run


class NoCidfile(Process):
    def __init__(self, command, **kwargs):
        super().__init__(command, **kwargs)
        Path(command[command.index("--cidfile") + 1]).unlink()


def test_clean_up_without_a_cidfile_removes_the_run_containers_by_label(tmp_path, monkeypatch):
    removed, containers = [], [CONTAINER]
    monkeypatch.setattr(execution.subprocess, "run", _docker(containers, removed))
    monkeypatch.setattr(execution.subprocess, "Popen", NoCidfile)
    assert backend().execute(RUN, workdir(tmp_path), 100, list) == IMAGE_ID
    assert removed == [CONTAINER]
    assert containers == []


def test_clean_up_that_cannot_list_containers_keeps_the_marker(tmp_path, monkeypatch):
    monkeypatch.setattr(execution.subprocess, "run", _docker([CONTAINER], [], listing_fails=True))
    monkeypatch.setattr(execution.subprocess, "Popen", NoCidfile)
    with pytest.raises(execution.ContainerCleanupError):
        backend().execute(RUN, workdir(tmp_path), 100, list)


def test_orphans_are_this_stores_containers_whose_run_has_no_live_marker(monkeypatch):
    live_run, orphan_run = "a" * 32, "d" * 32
    live_id, orphan_id = "1" * 64, "2" * 64
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        if command[1] == "ps":
            return subprocess.CompletedProcess(command, 0, stdout=f"{live_id}\t{live_run}\n{orphan_id}\t{orphan_run}\n")
        return subprocess.CompletedProcess(command, 0, stdout="")

    monkeypatch.setattr(execution.subprocess, "run", run)
    docker = backend()
    docker.reap_orphans(docker.containers(), frozenset({live_run}))
    assert "label=trace.firmware.store=" + STORE in commands[0]
    assert [command for command in commands if command[1] == "rm"] == [["docker", "rm", "-f", orphan_id]]


def test_orphan_reaping_removes_nothing_when_the_listing_fails(monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 1, stdout="")

    monkeypatch.setattr(execution.subprocess, "run", run)
    docker = backend()
    docker.reap_orphans(docker.containers(), frozenset())
    assert all(command[1] != "rm" for command in commands)


def test_diagnostic_limit_is_enforced_while_qemu_is_still_running(tmp_path, monkeypatch):
    class Chatty(Process):
        def __init__(self, command, **kwargs):
            super().__init__(command, **kwargs)
            kwargs["stderr"].write(b"x" * (execution._DIAGNOSTIC_LIMIT + 1))
            self.killed = False

        def poll(self):
            return -9 if self.killed else None

        def kill(self):
            self.killed = True

        def wait(self, timeout):
            return -9

    monkeypatch.setattr(execution, "_WALL_SECONDS", 10)
    monkeypatch.setattr(execution.subprocess, "run", _docker([], []))
    monkeypatch.setattr(execution.subprocess, "Popen", Chatty)
    with pytest.raises(ValueError, match="diagnostic output limit"):
        backend().execute(RUN, workdir(tmp_path), 100, list)


@pytest.mark.parametrize(("command", "valid"), [
    (b"I 0 0\n", True), (b"I 39 1\n", True), (b"I 40 1\n", False),
    (b"A 32 0\n", True), (b"A 39 3300\n", True), (b"A 31 0\n", False),
    (b"A 40 0\n", False), (b"A 32 3301\n", False), (b"A 32 00\n", False),
    (b"A 032 1\n", False), (b"A 32 -1\n", False),
])
def test_control_command_validation(command, valid):
    assert execution.valid_command(command) is valid


def test_realtime_enables_live_analog():
    expected = ['-machine', 'esp32,trace-end-ns=100', '-smp', '2', '-display', 'none', '-monitor', 'none',
                '-accel', 'tcg,tb-size=128', '-icount', 'shift=3,align=off,sleep=off', '-seed', '1', '-rtc',
                'base=2026-01-01T00:00:00,clock=vm', '-drive', 'file=/work/flash.bin,if=mtd,format=raw',
                '-drive', 'file=/work/efuse.bin,if=none,format=raw,id=efuse', '-global',
                'driver=nvram.esp32.efuse,property=drive,value=efuse', '-serial', 'file:/work/uart.log',
                '-chardev', 'file,id=tap,path=/work/tap.txt', '-global', 'driver=esp32.gpio,property=tap,value=tap',
                '-nic', 'none', '-global', 'driver=esp32.gpio,property=lab-script,value=/work/lab.script',
                '-chardev', 'file,id=lab-events,path=/work/lab.events', '-global',
                'driver=esp32.gpio,property=lab-events,value=lab-events', '-chardev',
                'stdio,id=lab-control,signal=off', '-global', 'driver=esp32.gpio,property=lab-control,value=lab-control']
    assert execution.qemu_arguments('/work', 100) == expected
    expected[expected.index('-icount') + 1] = 'shift=3,align=off,sleep=on'
    expected += ['-global', 'driver=esp32.gpio,property=lab-live-analog,value=on']
    assert execution.qemu_arguments('/work', 100, realtime=True) == expected


@pytest.mark.parametrize('missing', [False, True])
def test_stop_cleans_docker_and_requires_outputs(tmp_path, monkeypatch, missing):
    removed = []
    instances = []

    class Running(Process):
        def __init__(self, command, **kwargs):
            super().__init__(command, **kwargs)
            self.killed = False
            instances.append(self)
            if missing:
                (tmp_path / 'tap.txt').unlink()
        def poll(self):
            return -9 if self.killed else None
        def kill(self):
            self.killed = True
        def wait(self, timeout):
            return self.poll()

    monkeypatch.setattr(execution.subprocess, 'run', _docker([], removed))
    monkeypatch.setattr(execution.subprocess, 'Popen', Running)
    calls = []
    def pump():
        calls.append(1)
        return execution.STOP
    if missing:
        with pytest.raises(ValueError, match='missing'):
            backend().execute(RUN, workdir(tmp_path), 100, pump)
    else:
        assert backend().execute(RUN, workdir(tmp_path), 100, pump, realtime=True) == IMAGE_ID
        command = instances[0].command
        assert command[command.index("-icount") + 1] == "shift=3,align=off,sleep=on"
    assert instances[0].killed and removed == [CONTAINER] and len(calls) == 1


def test_the_docker_command_of_evidence_is_the_one_of_before(tmp_path):
    """Written down from the release before runs of users got a command of their own."""
    command = execution._command(Path("/store/run"), IMAGE_ID, 100, RUN, STORE, Path("/t/cid"), faults="t=50:stall=pro")
    assert command == [
        "docker", "run", "-i", "--pull", "never", "--cidfile", "/t/cid", "--name", "trace-run-aaaaaaaaaaaa",
        "--label", "trace.firmware.run=" + RUN, "--label", "trace.firmware.store=" + STORE,
        "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only",
        "--memory", "512m", "--pids-limit", "128", "--cpus", "2", "--ulimit", "fsize=16777216:16777216",
        "--shm-size", "16m", "--log-driver", "none", "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
        "--user", f"{os.getuid()}:{os.getgid()}", "--mount", "type=bind,src=/store/run,dst=/work",
        "--entrypoint", "timeout", IMAGE_ID, "--foreground", "-k", "5", "130", "qemu-system-xtensa",
        "-machine", "esp32,trace-end-ns=100,trace-faults=t=50:stall=pro", *execution.qemu_arguments("/work", 100)[2:]]


# --- runs of users ---------------------------------------------------------------------------------

LONG_NS = 3_600_000_000_000


def test_a_users_arguments_differ_in_the_end_and_the_clock_only():
    assert execution.user_arguments("/work", 100, realtime=True) == execution.qemu_arguments("/work", 100, realtime=True)
    long = execution.user_arguments("/work", LONG_NS, clock="/tmp/lab.clock")
    assert long[1] == f"esp32,trace-end-ns={LONG_NS}"
    assert long[2:] == [*execution.qemu_arguments("/work", 100)[2:],
                        "-global", "driver=esp32.gpio,property=lab-clock,value=/tmp/lab.clock"]


@pytest.mark.parametrize("end_ns", [0, 2**53, True, 1.0])
def test_a_users_chip_time_is_a_whole_number_that_json_keeps(end_ns):
    with pytest.raises(ValueError, match="end_ns"):
        execution.user_arguments("/work", end_ns)


def test_a_users_container_has_the_same_sandbox_without_a_file_limit(tmp_path):
    evidence = execution._command(tmp_path, IMAGE_ID, 100, RUN, STORE, tmp_path / "cid")
    users = execution._user_command(tmp_path, IMAGE_ID, 100, RUN, STORE, tmp_path / "cid")
    limit = evidence.index("--ulimit")
    until = evidence.index("--entrypoint")
    assert users[:until - 2] == evidence[:limit] + evidence[limit + 2:until]
    assert users[until - 2:until + 2] == ["--entrypoint", "sh", IMAGE_ID, "-c"]
    assert users[until + 3:until + 5] == ["guard", "qemu-system-xtensa"]


class Goes:
    directory, memory_bytes = Path(), 0

    def __init__(self):
        self.told = []

    def tick(self, reached, can_pause):
        return True

    def launched(self):
        self.told.append("launched")

    def accepted(self, engine):
        self.engine = engine
        self.told.append("accepted")

    def stands_still(self):
        self.told.append("stands still")

    def emulator_ended(self):
        self.told.append("ended")


@pytest.mark.parametrize(("status", "said", "error", "words"), [
    (0, b"trace-end-ns reached 100\n", None, ""),
    (0, b"", ValueError, "end marker"),
    (137, b"", Ended, "MEMORY"),
    (1, b"Property 'esp32.gpio.lab-clock' not found\n", execution.OldImage, "Build it again"),
    (1, b"Property 'esp32.gpio.lab-live-analog' not found\n", execution.OldImage, "Build it again"),
    (1, b"other\n", ValueError, "unsuccessfully"),
])
def test_how_a_users_container_ended(tmp_path, monkeypatch, status, said, error, words):
    class Users(Process):
        def __init__(self, command, **kwargs):
            super().__init__(command, **kwargs)
            kwargs["stderr"].seek(0)
            kwargs["stderr"].truncate()
            kwargs["stderr"].write(said)

        def poll(self):
            return status

        def wait(self, timeout):
            return status

    removed = []
    monkeypatch.setattr(execution.subprocess, "run", _docker([], removed))
    monkeypatch.setattr(execution.subprocess, "Popen", Users)
    allowance = Goes()
    if error is None:
        assert backend().execute(RUN, workdir(tmp_path), 100, list, allowance=allowance) == IMAGE_ID
    else:
        with pytest.raises(error, match=words):
            backend().execute(RUN, workdir(tmp_path), 100, list, allowance=allowance)
    assert removed == [CONTAINER]
    assert allowance.told == ["launched", "accepted", "ended"]
    assert allowance.engine == IMAGE_ID


def test_evidence_names_an_older_image_too(tmp_path, monkeypatch):
    class Old(Process):
        def __init__(self, command, **kwargs):
            super().__init__(command, **kwargs)
            kwargs["stderr"].write(b"Property 'esp32.gpio.lab-clock' not found\n")

        def poll(self):
            return 1

        def wait(self, timeout):
            return 1

    removed = []
    monkeypatch.setattr(execution.subprocess, "run", _docker([], removed))
    monkeypatch.setattr(execution.subprocess, "Popen", Old)
    with pytest.raises(execution.OldImage, match="Build it again"):
        backend().execute(RUN, workdir(tmp_path), 100, list)
    assert removed == [CONTAINER]


@pytest.mark.parametrize(("status", "size", "words"), [
    (-signal.SIGXFSZ, 0, "output limit exceeded"), (128 + signal.SIGXFSZ, 0, "output limit exceeded"),
    (1, execution.OUTPUT_LIMIT, "output limit exceeded"), (1, execution.OUTPUT_LIMIT - 1, "exited unsuccessfully"),
])
def test_evidence_that_fills_an_output_says_so(tmp_path, monkeypatch, status, size, words):
    class Full(Process):
        def __init__(self, command, **kwargs):
            super().__init__(command, **kwargs)
            os.truncate(tmp_path / "uart.log", size)

        def poll(self):
            return status

        def wait(self, timeout):
            return status

    monkeypatch.setattr(execution.subprocess, "run", _docker([], []))
    monkeypatch.setattr(execution.subprocess, "Popen", Full)
    with pytest.raises(ValueError, match=words):
        backend().execute(RUN, workdir(tmp_path), 100, list)


def test_a_users_run_hears_of_its_end_before_the_container_is_removed(tmp_path, monkeypatch):
    removed, removed_at_end = [], []

    class Ends(Goes):
        def emulator_ended(self):
            removed_at_end.append(list(removed))

    class Finished(Process):
        def __init__(self, command, **kwargs):
            super().__init__(command, **kwargs)
            kwargs["stderr"].seek(0)
            kwargs["stderr"].truncate()
            kwargs["stderr"].write(b"trace-end-ns reached 100\n")

    monkeypatch.setattr(execution.subprocess, "run", _docker([], removed))
    monkeypatch.setattr(execution.subprocess, "Popen", Finished)
    backend().execute(RUN, workdir(tmp_path), 100, list, allowance=Ends())
    assert removed_at_end == [[]] and removed == [CONTAINER]


class Stalled(Process):
    """A Docker client that does not come back. It creates what `creates` names."""

    creates = ()

    def __init__(self, command, **_kwargs):
        self.stdin = open("/dev/null", "wb", buffering=0)  # noqa: SIM115 - closed by execute
        self.status = None
        if "container" in self.creates:
            Path(command[command.index("--cidfile") + 1]).write_text(CONTAINER)
        if "output" in self.creates:
            root = command[command.index("--mount") + 1].split(",")[1].removeprefix("src=")
            (Path(root) / "tap.txt").write_text("trace-tap 1\n")

    def poll(self):
        return self.status

    def kill(self):
        self.status = -9

    def wait(self, timeout):
        return self.status


@pytest.mark.parametrize(("creates", "started_at", "error"), [
    ((), None, ValueError),
    (("container",), "0001-01-01T00:00:00Z", ValueError),
    (("container",), None, ValueError),
    (("container",), "2026-12-25T22:00:00.5Z", Ended),
    (("container", "output"), None, Ended),
])
def test_the_limit_ends_only_a_container_that_has_started(tmp_path, monkeypatch, creates, started_at, error):
    """`started_at` is what Docker says. None: it does not answer."""
    class OverTheLimit(Goes):
        def tick(self, reached, can_pause):
            raise Ended("LIMIT")

    def docker(command, **_kwargs):
        if command[1] == "inspect":
            return subprocess.CompletedProcess(command, int(started_at is None), stdout=f"{started_at or ''}\n")
        return subprocess.CompletedProcess(command, 0, stdout=_resolved(command), stderr="")

    monkeypatch.setattr(execution.subprocess, "run", docker)
    monkeypatch.setattr(execution.subprocess, "Popen", type("Client", (Stalled,), {"creates": creates}))
    with pytest.raises(error, match="LIMIT" if error is Ended else "did not start"):
        backend().execute(RUN, workdir(tmp_path), 100, list, allowance=OverTheLimit())


def test_other_ends_do_not_ask_whether_the_container_started(tmp_path, monkeypatch):
    class Stopped(Goes):
        def tick(self, reached, can_pause):
            raise Ended("STOPPED")

    asked = []
    monkeypatch.setattr(execution.subprocess, "run", lambda command, **_kwargs: asked.append(command[1]) or
                        subprocess.CompletedProcess(command, 0, stdout=_resolved(command), stderr=""))
    monkeypatch.setattr(execution.subprocess, "Popen", Stalled)
    with pytest.raises(Ended, match="STOPPED"):
        backend().execute(RUN, workdir(tmp_path), 100, list, allowance=Stopped())
    assert "inspect" not in asked


def test_every_worker_may_use_docker():
    assert backend().hold() and backend().hold()


def test_a_scheduled_fault_is_for_evidence(tmp_path):
    with pytest.raises(ValueError, match="evidence"):
        backend().execute(RUN, workdir(tmp_path), 100, list, faults="t=50:stall=pro", allowance=Goes())


# Like QEMU, it keeps eight bytes in the clock from the start and changes them in place, so no copy is ever empty.
GUARDED = """
import os, sys, threading, time
clock = os.open(sys.argv[2] + "/lab.clock", os.O_WRONLY | os.O_CREAT)
os.pwrite(clock, bytes(8), 0)
def count():
    for step in range(10**6):
        open(sys.argv[1] + "/steps", "a").write("s")
        os.pwrite(clock, step.to_bytes(8, "little"), 0)
        time.sleep(0.01)
open(sys.argv[1] + "/pid", "w").write(str(os.getpid()))
threading.Thread(target=count, daemon=True).start()
for line in sys.stdin:
    open(sys.argv[1] + "/lines", "a").write(line)
    if line == "I 9 1\\n":
        break
time.sleep(0.2)
sys.exit(3)
"""


@pytest.fixture
def guarded(tmp_path):
    """The guard of a user's container around a stand-in, with folders of the test in place of the container's."""
    work, temporary = tmp_path / "work", tmp_path / "tmp"
    work.mkdir()
    temporary.mkdir()
    text = execution._GUARD.read_text().replace("/tmp/", f"{temporary}/").replace("/work/", f"{work}/")
    process = subprocess.Popen(["sh", "-c", text, "guard", sys.executable, "-c", GUARDED, str(work), str(temporary)],
                               stdin=subprocess.PIPE)
    process.work = work
    wait_until(lambda: (work / "steps").exists())
    yield process
    process.kill()
    process.wait(timeout=10)


def wait_until(condition):
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, "not in time"
        time.sleep(0.02)


def say(process, line):
    process.stdin.write(line)
    process.stdin.flush()


def count_steps(process):
    return (process.work / "steps").stat().st_size


def test_the_guard_pauses_goes_on_and_shows_the_clock(guarded):
    say(guarded, b"P\n")
    time.sleep(0.3)
    paused = count_steps(guarded)
    time.sleep(0.3)
    assert count_steps(guarded) == paused
    say(guarded, b"C\nK\n")
    wait_until(lambda: count_steps(guarded) > paused + 5)
    say(guarded, b"K\n")
    wait_until(lambda: int.from_bytes((guarded.work / "lab.clock").read_bytes(), "little") > paused)


@pytest.mark.skipif(sys.platform != "linux", reason="the guard looks into /proc")
def test_the_guard_says_that_a_pause_holds_and_numbers_it(guarded):
    stage = folder(guarded.work)
    say(guarded, b"K\n")
    assert stage.confirmed_pauses() == 0
    for number in (1, 2):
        say(guarded, b"P\n")
        wait_until(partial(confirms, guarded, stage, number))
        paused = count_steps(guarded)
        time.sleep(0.1)
        assert count_steps(guarded) == paused
        say(guarded, b"C\n")
        wait_until(partial(has_more_steps, guarded, paused))


def confirms(process, stage, number):
    say(process, b"K\n")
    return stage.confirmed_pauses() == number


def has_more_steps(process, count):
    return count_steps(process) > count


@pytest.mark.skipif(sys.platform != "linux", reason="the guard looks into /proc")
def test_the_guard_confirms_no_pause_of_an_emulator_that_works(tmp_path):
    """The signal to stop is taken out of the guard, so the emulator goes on."""
    text = execution._GUARD.read_text().replace("/tmp/", f"{tmp_path}/").replace("/work/", f"{tmp_path}/")
    text = text.replace("kill -STOP", "kill -0")
    process = subprocess.Popen(["sh", "-c", text, "guard", "sleep", "60"], stdin=subprocess.PIPE)
    try:
        for line in (b"P\n", b"K\n", b"K\n"):
            say(process, line)
            time.sleep(0.1)
        assert folder(tmp_path).confirmed_pauses() == 0
    finally:
        process.stdin.close()
        process.wait(timeout=5)


def test_the_guard_hands_on_inputs_and_the_exit_status(guarded):
    say(guarded, b"I 4 1\nK\nA 32 3300\nI 9 1\n")
    assert guarded.wait(timeout=10) == 3
    assert (guarded.work / "lines").read_text() == "I 4 1\nA 32 3300\nI 9 1\n"
    last = (guarded.work.parent / "tmp" / "lab.clock").read_bytes()
    assert (guarded.work / "lab.clock").read_bytes() == last


@pytest.mark.parametrize("line", [b"K\n", b"P\n"])
def test_the_guard_ends_a_run_whose_worker_is_gone(guarded, line):
    say(guarded, line)
    guarded.stdin.close()
    assert guarded.wait(timeout=5) == 128 + signal.SIGKILL
    with pytest.raises(ProcessLookupError):
        os.kill(int((guarded.work / "pid").read_text()), 0)


def test_the_guard_ends_with_a_command_that_fails_at_once(tmp_path):
    text = execution._GUARD.read_text().replace("/tmp/", f"{tmp_path}/")
    process = subprocess.Popen(["sh", "-c", text, "guard", "sh", "-c", "exit 7"], stdin=subprocess.PIPE)
    try:
        assert process.wait(timeout=5) == 7
    finally:
        process.kill()


# --- places ------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("count", "served"), [
    (1, ["live long short qualification impedance"]),
    (2, ["live long short", "qualification impedance"]),
    (3, ["live long short", "short", "qualification impedance"]),
    (4, ["live long short"] * 2 + ["short", "qualification impedance"]),
    (5, ["live long short"] * 3 + ["short", "qualification impedance"]),
    (6, ["live long short"] * 3 + ["short", "qualification", "impedance"]),
    (7, ["live long short"] * 4 + ["short", "qualification", "impedance"]),
    (8, ["live long short"] * 5 + ["short", "qualification", "impedance"]),
])
def test_what_each_place_serves(count, served):
    folders = [Path(f"/run/{number}") for number in range(count)]
    found = execution.places(folders)
    assert [place.serves for place in found] == [frozenset(kinds.split()) for kinds in served]
    assert [place.folder for place in found] == folders
    assert [place.name for place in found] == ["service", *(f"service-{number}" for number in range(2, count + 1))]


def test_the_places_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("TRACE_EMULATOR_DIR", "/run/a:/run/b")
    assert [str(place.folder) for place in execution.service_places()] == ["/run/a", "/run/b"]
    monkeypatch.delenv("TRACE_EMULATOR_DIR")
    assert [str(place.folder) for place in execution.service_places()] == ["/run/trace-emulator"]


@pytest.mark.parametrize(("gibibytes", "count"), [(0.5, 1), (1, 1), (3.9, 3), (64, 6)])
def test_a_local_worker_has_a_place_for_each_gibibyte(monkeypatch, gibibytes, count):
    monkeypatch.setattr(execution, "memory_bytes", lambda: int(gibibytes * 2**30))
    assert len(execution.local_places()) == count


@pytest.mark.parametrize(("given", "count"), [
    ("0", 0), ("1", 1), ("7", 7), ("16", 16), ("18", 16), ("99", 16),
    # Compose reads these as numbers, too, and gives them to the worker as they are.
    ("+5", 5), ("0000000001", 1), ("010", 10), ("-0", 0), ("1000000000", 16), ("9223372036854775807", 16),
    pytest.param("0" * 5000 + "1", 1, id="1 after 5000 zeros"), pytest.param("+" + "0" * 5000 + "18", 16, id="+18 after 5000 zeros"),
    pytest.param("-" + "0" * 5000, 0, id="- and 5000 zeros")])
def test_the_number_of_emulators_comes_from_the_environment(monkeypatch, given, count):
    monkeypatch.setenv("TRACE_EMULATOR_DIR", "/run/all")
    monkeypatch.setenv("TRACE_EMULATORS", given)
    found = execution.service_places()
    assert [(str(place.folder), str(place.seat)) for place in found] == [
        ("/run/all", f"/run/all/seat-{number}.sock") for number in range(1, count + 1)]
    alike = execution.places([Path("/run/all")] * count)
    assert [(place.name, place.serves) for place in found] == [(place.name, place.serves) for place in alike]


@pytest.mark.parametrize("given", ["", "-", "-1", "-01", "abc", "2.5", "x7", "7 ", "7\n", "0x10", "1_0", "1e1", "\u0663"])
def test_what_is_no_number_of_emulators_is_refused_with_a_sentence(monkeypatch, given):
    monkeypatch.setenv("TRACE_EMULATORS", given)
    with pytest.raises(ValueError, match="must be a whole number from 0 to 16") as refused:
        execution.service_places()
    assert f"is '{given}'" in str(refused.value)


@pytest.mark.parametrize("given", ["9" * 5000, "-" + "0" * 5000 + "1"], ids=["5000 digits", "-1 after 5000 zeros"])
def test_absurdly_many_digits_get_the_same_sentence(monkeypatch, given):
    monkeypatch.setenv("TRACE_EMULATORS", given)
    with pytest.raises(ValueError, match="must be a whole number from 0 to 16") as refused:
        execution.service_places()
    assert len(str(refused.value)) < 150


def test_seats_need_the_one_folder_of_the_new_compose_file(monkeypatch):
    monkeypatch.setenv("TRACE_EMULATORS", "2")
    monkeypatch.setenv("TRACE_EMULATOR_DIR", "/run/a:/run/b")
    with pytest.raises(ValueError, match="one folder"):
        execution.service_places()


# --- qualification and impedance -----------------------------------------------------------------------

HOLDER = """
import sys, time
from pathlib import Path
from tracecad.firmware.execution import Interlock
lock = Interlock(Path(sys.argv[1]), exclusive=sys.argv[3] == "True")
turn = None
while turn is None:
    turn = lock.enter(sys.argv[2])
    time.sleep(0.02)
print("works", flush=True)
time.sleep(600)
"""


@pytest.fixture
def elsewhere(tmp_path):
    """Another process that has entered as `kind`."""
    started = []

    def enter(kind, exclusive=True):
        process = subprocess.Popen([sys.executable, "-c", HOLDER, str(tmp_path), kind, str(exclusive)],
                                   stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
        started.append(process)
        assert process.stdout.readline() == "works\n"
        return process

    yield enter
    for process in started:
        process.kill()
        process.wait(timeout=10)


@pytest.mark.parametrize(("mine", "other"), [("qualification", "impedance"), ("impedance", "qualification")])
def test_the_two_never_work_at_once_and_a_killed_one_frees_its_turn(tmp_path, elsewhere, mine, other):
    lock = Interlock(tmp_path, exclusive=True)
    process = elsewhere(other)
    assert lock.works(other) and not lock.works(mine)
    assert lock.enter(mine) is None
    process.kill()
    process.wait(timeout=10)
    assert not lock.works(other)
    turn = lock.enter(mine)
    assert turn is not None and lock.works(mine)
    os.close(turn)


def test_both_work_at_once_where_there_is_room(tmp_path, elsewhere):
    elsewhere("impedance", exclusive=False)
    lock = Interlock(tmp_path, exclusive=False)
    turn = lock.enter("qualification")
    assert turn is not None
    assert lock.enter("qualification") is None
    os.close(turn)
    again = lock.enter("qualification")
    assert again is not None
    os.close(again)


def test_who_went_last_lets_the_other_begin_for_three_seconds(tmp_path, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(execution.time, "monotonic", lambda: now[0])
    worker, kisi = Interlock(tmp_path, exclusive=True), Interlock(tmp_path, exclusive=True)
    os.close(worker.enter("qualification"))
    now[0] += 60
    assert worker.enter("qualification") is None
    turn = kisi.enter("impedance")
    assert turn is not None
    os.close(turn)
    assert kisi.enter("impedance") is None
    turn = worker.enter("qualification")
    assert turn is not None
    os.close(turn)
    now[0] += 60
    assert worker.enter("qualification") is None
    now[0] += 2.9
    assert worker.enter("qualification") is None
    now[0] += 0.2
    turn = worker.enter("qualification")
    assert turn is not None
    os.close(turn)


@pytest.fixture
def one_failure(monkeypatch):
    """The next call of a function fails as on a full disk. Later ones work again."""
    def fail_once(owner, name):
        original, failed = getattr(owner, name), []

        def call(*args, **kwargs):
            if not failed:
                failed.append(True)
                raise OSError(errno.ENOSPC, "No space left on device")
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, call)

    return fail_once


@pytest.mark.parametrize("kind", ["qualification", "impedance"])
def test_a_full_disk_for_a_moment_takes_no_turn_for_ever(tmp_path, one_failure, kind):
    lock = Interlock(tmp_path, exclusive=True)
    one_failure(Path, "write_text")
    with pytest.raises(OSError, match="No space"):
        lock.enter(kind)
    assert not lock.works(kind)
    turn = lock.enter(kind)
    assert turn is not None
    os.close(turn)


def test_a_lock_that_fails_leaves_no_descriptor(tmp_path, one_failure, monkeypatch):
    closed, close = [], os.close
    monkeypatch.setattr(execution.os, "close", lambda descriptor: closed.append(descriptor) or close(descriptor))
    one_failure(execution.fcntl, "flock")
    with pytest.raises(OSError, match="No space"):
        execution._try_lock(tmp_path / "x.lock")
    assert len(closed) == 1
