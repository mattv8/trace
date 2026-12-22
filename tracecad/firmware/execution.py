"""Bounded, isolated Docker lifecycle for a firmware lab QEMU process."""

import os
import queue
import re
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from tracecad.esp32.emulator import Launch, arguments

_WALL_SECONDS = 120
_DOCKER_SECONDS = 10
_OUTPUT_LIMIT = 16 * 1024 * 1024
_DIAGNOSTIC_LIMIT = 1024 * 1024
_COMMAND_LIMIT = 4096
_IMAGE = re.compile(r"[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9._-]+)?", re.ASCII)
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}", re.ASCII)
_COMMAND = re.compile(rb"I (?:0|[1-9][0-9]?) [01]\n", re.ASCII)
_OUTPUTS = ("tap.txt", "lab.events", "uart.log")


class ContainerCleanupError(ValueError):
    pass


def _environment() -> dict[str, str]:
    return {key: os.environ[key] for key in ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONTEXT")
            if key in os.environ}


def _resolve(image: str, env: dict[str, str]) -> str:
    if not isinstance(image, str) or not _IMAGE.fullmatch(image):
        raise ValueError("invalid trusted image tag")
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=_DOCKER_SECONDS, env=env, check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("image resolution failed") from error
    identity = result.stdout.strip()
    if result.returncode or not _IMAGE_ID.fullmatch(identity):
        raise ValueError("image resolution failed")
    return identity


def _validate_workdir(workdir: Path) -> Path:
    root = Path(workdir)
    if (root.is_symlink() or not root.is_dir()
            or root.stat().st_uid != os.getuid() or stat.S_IMODE(root.stat().st_mode) & 0o077):
        raise ValueError("invalid work directory")
    root = root.absolute()
    if any(char in str(root) for char in (",", "\n", "\r")):
        raise ValueError("invalid work directory path")
    for name in ("flash.bin", "efuse.bin", "lab.script"):
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"invalid {name}")
    if any((root / name).exists() or (root / name).is_symlink() for name in _OUTPUTS):
        raise ValueError("output already exists")
    return root


def _command(root: Path, image: str, end_ns: int, run_id: str, store_label: str) -> list[str]:
    qemu = arguments(Launch(workdir=root, end_ns=end_ns), "/work")
    qemu += [
        "-global", "driver=esp32.gpio,property=lab-script,value=/work/lab.script",
        "-chardev", "file,id=lab-events,path=/work/lab.events",
        "-global", "driver=esp32.gpio,property=lab-events,value=lab-events",
        "-chardev", "stdio,id=lab-control,signal=off",
        "-global", "driver=esp32.gpio,property=lab-control,value=lab-control",
    ]
    return [
        "docker", "run", "-i", "--pull", "never", "--name", "trace-firmware-" + run_id,
        "--label", "trace.firmware.run=" + run_id, "--label", "trace.firmware.store=" + store_label,
        "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--read-only", "--memory", "512m", "--pids-limit", "128", "--cpus", "2",
        "--ulimit", f"fsize={_OUTPUT_LIMIT}:{_OUTPUT_LIMIT}", "--shm-size", "16m",
        "--log-driver", "none", "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--mount", f"type=bind,src={root},dst=/work", "--entrypoint", "timeout",
        image, "--foreground", "-k", "5", str(_WALL_SECONDS + 10), "qemu-system-xtensa", *qemu,
    ]


def _check_outputs(root: Path, diagnostics) -> None:
    if os.fstat(diagnostics.fileno()).st_size > _DIAGNOSTIC_LIMIT:
        raise ValueError("diagnostic output limit exceeded")
    for name in _OUTPUTS:
        path = root / name
        if path.is_symlink() or (path.exists() and
                                 (not path.is_file() or path.stat().st_size > _OUTPUT_LIMIT)):
            raise ValueError(f"invalid or oversized {name}")


def _pump_commands(pump, requests, responses, stopped):
    while not stopped.is_set():
        try:
            requests.get(timeout=0.1)
        except queue.Empty:
            continue
        if stopped.is_set():
            return
        try:
            responses.put((pump(), None))
        except Exception as error:  # noqa: BLE001 - surface callback failures as execution errors
            responses.put((None, error))


def _supervise(process, root: Path, diagnostics, pump: Callable[[], list[bytes]]) -> int:
    deadline = time.monotonic() + _WALL_SECONDS
    pending = bytearray()
    requests, responses = queue.Queue(maxsize=1), queue.Queue(maxsize=1)
    stopped = threading.Event()
    threading.Thread(target=_pump_commands, args=(pump, requests, responses, stopped), daemon=True).start()
    requests.put_nowait(None)
    try:
        os.set_blocking(process.stdin.fileno(), False)
        return _supervise_loop(process, root, diagnostics, deadline, pending, requests, responses)
    finally:
        stopped.set()


def _supervise_loop(process, root, diagnostics, deadline, pending, requests, responses):
    while True:
        now = time.monotonic()
        if now >= deadline:
            raise ValueError("QEMU wall timeout")
        _check_outputs(root, diagnostics)
        status = process.poll()
        if status is not None:
            if pending:
                raise ValueError("control stream disconnected")
            return status
        try:
            commands, error = responses.get_nowait()
        except queue.Empty:
            commands, error = [], None
        else:
            if error is not None:
                raise ValueError("control pump failed") from error
            if not isinstance(commands, list):
                raise ValueError("invalid control commands")  # noqa: TRY004 - public error contract
            requests.put_nowait(None)
        for command in commands:
            if (not isinstance(command, bytes) or not _COMMAND.fullmatch(command)
                    or int(command.split()[1]) > 39):
                raise ValueError("invalid control command")
            pending.extend(command)
            if len(pending) > _COMMAND_LIMIT:
                raise ValueError("control backlog exceeded")
        if pending:
            try:
                count = os.write(process.stdin.fileno(), pending)
                if count <= 0:
                    raise ValueError("control stream disconnected")
                del pending[:count]
            except BlockingIOError:
                pass
            except OSError as error:
                raise ValueError("control stream disconnected") from error
        time.sleep(min(0.02, max(0, deadline - time.monotonic())))


def execute(workdir: Path, image: str, end_ns: int, pump: Callable[[], list[bytes]],
            run_id: str, store_label: str) -> str:
    """Run one QEMU process and return its immutable Docker image ID on completion."""
    if type(end_ns) is not int or not 1 <= end_ns <= 60_000_000_000 or not callable(pump):
        raise ValueError("invalid execution parameters")
    if not re.fullmatch(r"[0-9a-f]{32}", run_id) or not re.fullmatch(r"[0-9a-f]{64}", store_label):
        raise ValueError("invalid run identity")
    root = _validate_workdir(workdir)
    env = _environment()
    identity = _resolve(image, env)
    name = "trace-firmware-" + run_id
    process = None
    cleanup_error = None
    try:
        with tempfile.TemporaryFile() as diagnostics:
            try:
                process = subprocess.Popen(
                    _command(root, identity, end_ns, run_id, store_label), stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL, stderr=diagnostics, env=env,
                )
                status = _supervise(process, root, diagnostics, pump)
                if status:
                    raise ValueError("QEMU exited unsuccessfully")
                _check_outputs(root, diagnostics)
                diagnostics.seek(0)
                if f"trace-end-ns reached {end_ns}".encode() not in diagnostics.read().split(b"\n")[:-1]:
                    raise ValueError("missing QEMU end marker")
                if any(not (root / output).is_file() for output in _OUTPUTS):
                    raise ValueError("missing QEMU output")
            finally:
                if process is not None:
                    try:
                        result = subprocess.run(
                            ["docker", "rm", "-f", name], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=_DOCKER_SECONDS, env=env, check=False,
                        )
                        if result.returncode:
                            cleanup_error = "container cleanup failed"
                    except (OSError, subprocess.SubprocessError):
                        cleanup_error = "container cleanup failed"
                    try:
                        if process.poll() is None:
                            process.kill()
                        if process.wait(timeout=_DOCKER_SECONDS) != process.poll():
                            cleanup_error = "inconsistent process exit status"
                        process.stdin.close()
                    except (OSError, subprocess.SubprocessError):
                        cleanup_error = "process cleanup failed"
                if cleanup_error:
                    raise ContainerCleanupError(cleanup_error)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("QEMU execution failed") from error
    return identity
