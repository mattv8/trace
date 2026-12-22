import subprocess
from pathlib import Path

import pytest

from tracecad.firmware import execution

IMAGE_ID = "sha256:" + "a" * 64


def test_command_has_run_identity_labels_and_inner_timeout(tmp_path):
    run_id, store = "a" * 32, "b" * 64
    command = execution._command(tmp_path, IMAGE_ID, 100, run_id, store)
    assert command[command.index("--name") + 1] == "trace-firmware-" + run_id
    assert "trace.firmware.run=" + run_id in command
    assert "trace.firmware.store=" + store in command
    assert command[command.index("--entrypoint") + 1] == "timeout"
    timeout = command[command.index(IMAGE_ID) + 1:]
    assert timeout[:3] == ["--foreground", "-k", "5"]
    assert int(timeout[3]) > execution._WALL_SECONDS
    assert timeout[4] == "qemu-system-xtensa"


def workdir(tmp_path):
    for name in ("flash.bin", "efuse.bin", "lab.script"):
        (tmp_path / name).write_bytes(b"data")
    return tmp_path


class Process:
    def __init__(self, command, **kwargs):
        self.command = command
        self.stdin = open("/dev/null", "wb", buffering=0)  # noqa: SIM115 - closed by execute
        kwargs["stderr"].write(b"trace-end-ns reached 100\n")
        root = command[command.index("--mount") + 1].split(",")[1].removeprefix("src=")
        for name in ("tap.txt", "lab.events", "uart.log"):
            (Path(root) / name).write_text("test\n")

    def poll(self):
        return 0

    def wait(self, timeout):
        return 0


def test_launch_uses_immutable_image_and_sandbox(tmp_path, monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=IMAGE_ID + "\n")

    def launch(command, **kwargs):
        commands.append(command)
        return Process(command, **kwargs)

    monkeypatch.setattr(execution.subprocess, "run", run)
    monkeypatch.setattr(execution.subprocess, "Popen", launch)
    assert execution.execute(workdir(tmp_path), "trusted:qemu", 100, list, "a" * 32, "b" * 64) == IMAGE_ID
    command = commands[1]
    assert command[command.index("--network") + 1] == "none"
    assert command[command.index("--cap-drop") + 1] == "ALL"
    assert "--memory" in command and "--pids-limit" in command
    assert IMAGE_ID in command and "trusted:qemu" not in command
    assert "-i" in command and "-monitor" in command
    assert commands[-1][:3] == ["docker", "rm", "-f"]


def test_missing_end_marker_is_error(tmp_path, monkeypatch):
    monkeypatch.setattr(execution.subprocess, "run", lambda *a, **kw:
                        subprocess.CompletedProcess(a[0], 0, stdout=IMAGE_ID + "\n"))

    class NoMarker(Process):
        def __init__(self, command, **kwargs):
            self.stdin = open("/dev/null", "wb", buffering=0)  # noqa: SIM115 - closed by execute

    monkeypatch.setattr(execution.subprocess, "Popen", NoMarker)
    with pytest.raises(ValueError, match="marker"):
        execution.execute(workdir(tmp_path), "trusted:qemu", 100, list, "a" * 32, "b" * 64)


def test_rejects_untrusted_image_id_response(tmp_path, monkeypatch):
    monkeypatch.setattr(execution.subprocess, "run", lambda *a, **kw:
                        subprocess.CompletedProcess(a[0], 0, stdout="not-an-id\n"))
    with pytest.raises(ValueError, match="image"):
        execution.execute(workdir(tmp_path), "trusted:qemu", 100, list, "a" * 32, "b" * 64)


@pytest.mark.parametrize("failure", ["exit", "cleanup", "unterminated"])
def test_execution_failures_are_not_success(tmp_path, monkeypatch, failure):
    def run(command, **kwargs):
        code = int(command[1] == "rm" and failure == "cleanup")
        return subprocess.CompletedProcess(command, code, stdout=IMAGE_ID + "\n")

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
        execution.execute(workdir(tmp_path), "trusted:qemu", 100, list, "a" * 32, "b" * 64)


def test_short_control_writes_are_retried(tmp_path, monkeypatch):
    writes = []

    class Running(Process):
        def poll(self):
            return 0 if len(writes) >= 2 else None

    monkeypatch.setattr(execution.subprocess, "run", lambda *a, **kw:
                        subprocess.CompletedProcess(a[0], 0, stdout=IMAGE_ID + "\n"))
    monkeypatch.setattr(execution.subprocess, "Popen", Running)
    monkeypatch.setattr(execution, "_WALL_SECONDS", 2)
    monkeypatch.setattr(execution.os, "write", lambda fd, data: writes.append(bytes(data)) or min(3, len(data)))
    commands = iter([[b"I 4 1\n"]])
    assert execution.execute(workdir(tmp_path), "trusted:qemu", 100, lambda: next(commands, []),
                             "a" * 32, "b" * 64) == IMAGE_ID
    assert writes == [b"I 4 1\n", b" 1\n"]


def test_timeout_still_removes_container(tmp_path, monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=IMAGE_ID + "\n")

    monkeypatch.setattr(execution.subprocess, "run", run)
    monkeypatch.setattr(execution.subprocess, "Popen", Process)
    monkeypatch.setattr(execution, "_WALL_SECONDS", 0)
    with pytest.raises(ValueError, match="timeout"):
        execution.execute(workdir(tmp_path), "trusted:qemu", 100, list, "a" * 32, "b" * 64)
    assert commands[-1][:3] == ["docker", "rm", "-f"]


def test_workdir_must_be_private(tmp_path):
    workdir(tmp_path).chmod(0o755)
    with pytest.raises(ValueError, match="directory"):
        execution.execute(tmp_path, "trusted:qemu", 100, list, "a" * 32, "b" * 64)
