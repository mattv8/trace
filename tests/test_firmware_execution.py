import subprocess
from pathlib import Path

import pytest
from firmware_fakes import FakeBackend, folder

from tracecad.firmware import execution
from tracecad.firmware.execution import DockerBackend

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


def test_launch_uses_immutable_image_and_sandbox(tmp_path, monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=_resolved(command))

    def launch(command, **kwargs):
        commands.append(command)
        return Process(command, **kwargs)

    monkeypatch.setattr(execution.subprocess, "run", run)
    monkeypatch.setattr(execution.subprocess, "Popen", launch)
    assert backend().execute(RUN, workdir(tmp_path), 100, list) == IMAGE_ID
    command = commands[1]
    assert command[command.index("--network") + 1] == "none"
    assert command[command.index("--cap-drop") + 1] == "ALL"
    assert "--memory" in command and "--pids-limit" in command
    assert IMAGE_ID in command and "trusted:qemu" not in command
    assert "-i" in command and "-monitor" in command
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


def test_realtime_changes_only_icount():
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


def test_fake_backend_records_options(tmp_path):
    fake = FakeBackend(lambda *args: "identity")
    assert fake.execute(RUN, folder(tmp_path), 100, list, realtime=True) == "identity"
    assert fake.options == [{"realtime": True}]
