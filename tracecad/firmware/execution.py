"""Firmware QEMU back ends: a Docker container for source checkouts, the emulator service in the stack."""

import fcntl
import os
import queue
import re
import socket
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import BinaryIO

from tracecad.esp32.emulator import Launch, arguments
from tracecad.firmware import emulator_service

_WALL_SECONDS = 120
_DOCKER_SECONDS = 10
OUTPUT_LIMIT = 16 * 1024 * 1024
_DIAGNOSTIC_LIMIT = 1024 * 1024
_COMMAND_LIMIT = 4096
_IMAGE = re.compile(r"[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9._-]+)?", re.ASCII)
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}", re.ASCII)
_RUN_ID = re.compile(r"[0-9a-f]{32}", re.ASCII)
_STORE_LABEL = re.compile(r"[0-9a-f]{64}", re.ASCII)
_COMMAND = re.compile(rb"I (?:0|[1-9][0-9]?) [01]\n", re.ASCII)
OUTPUTS = ("tap.txt", "lab.events", "uart.log")
STOP = object()
INPUTS = ("flash.bin", "efuse.bin", "lab.script")
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_WRITE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class ContainerCleanupError(ValueError):
    pass


def valid_command(command: object) -> bool:
    """A GPIO control line the emulator may receive; the service applies the same rule."""
    return (isinstance(command, bytes) and _COMMAND.fullmatch(command) is not None
            and int(command.split()[1]) <= 39)


def qemu_arguments(root: str, end_ns: int, *, realtime: bool = False, faults: str | None = None) -> list[str]:
    """QEMU arguments for a run whose files are under `root`, as the process sees them."""
    qemu = arguments(Launch(workdir=Path(root), end_ns=end_ns, faults=faults), root)
    if realtime:
        qemu[qemu.index("-icount") + 1] = "shift=3,align=off,sleep=on"
    return qemu + [
        "-global", "driver=esp32.gpio,property=lab-script,value=" + f"{root}/lab.script",
        "-chardev", f"file,id=lab-events,path={root}/lab.events",
        "-global", "driver=esp32.gpio,property=lab-events,value=lab-events",
        "-chardev", "stdio,id=lab-control,signal=off",
        "-global", "driver=esp32.gpio,property=lab-control,value=lab-control",
    ]


def end_marker(end_ns: int) -> str:
    """The line QEMU prints when the virtual-time bound is reached; a run without it is not complete."""
    return f"trace-end-ns reached {end_ns}"


def container_name(run_id: str) -> str:
    return "trace-run-" + run_id[:12]


class RunFolder:
    """Descriptor of one run folder. Files are reached by name relative to it, never by a path."""

    def __init__(self, descriptor: int, path: Path):
        self.descriptor = descriptor
        self.path = path

    def create(self, name: str, data: bytes) -> None:
        with os.fdopen(os.open(name, _WRITE_FLAGS, 0o600, dir_fd=self.descriptor), "wb") as target:
            target.write(data)

    def stat(self, name: str) -> os.stat_result | None:
        try:
            return os.stat(name, dir_fd=self.descriptor, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def open(self, name: str) -> BinaryIO:
        """Open a regular file without following links; a FIFO or directory is refused without blocking."""
        descriptor = os.open(name, _READ_FLAGS, dir_fd=self.descriptor)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ValueError(f"invalid {name}")
        except BaseException:
            os.close(descriptor)
            raise
        return os.fdopen(descriptor, "rb")


@contextmanager
def open_directory(path: Path):
    descriptor = os.open(path, _DIRECTORY_FLAGS)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def open_child(parent: int, name: str) -> int:
    """Open a directory inside an open directory, refusing links."""
    return os.open(name, _DIRECTORY_FLAGS, dir_fd=parent)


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


def _validate_stage(stage: RunFolder) -> None:
    info = os.fstat(stage.descriptor)
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077):
        raise ValueError("invalid work directory")
    if any(char in str(stage.path) for char in (",", "\n", "\r")):
        raise ValueError("invalid work directory path")
    for name in INPUTS:
        if not _is_regular(stage, name):
            raise ValueError(f"invalid {name}")
    if any(stage.stat(name) is not None for name in OUTPUTS):
        raise ValueError("output already exists")


def _is_regular(stage: RunFolder, name: str) -> bool:
    info = stage.stat(name)
    return info is not None and stat.S_ISREG(info.st_mode)


def _check_outputs(stage: RunFolder) -> None:
    for name in OUTPUTS:
        info = stage.stat(name)
        if info is not None and (not stat.S_ISREG(info.st_mode) or info.st_size > OUTPUT_LIMIT):
            raise ValueError(f"invalid or oversized {name}")


def _check_parameters(run_id: str, end_ns: int, pump) -> None:
    if type(end_ns) is not int or not 1 <= end_ns <= 60_000_000_000 or not callable(pump):
        raise ValueError("invalid execution parameters")
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValueError("invalid run identity")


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


class _Commands:
    """Runs the pump on its own thread so that a slow ledger never stalls the QEMU loop."""

    def __init__(self, pump):
        self.requests, self.responses = queue.Queue(maxsize=1), queue.Queue(maxsize=1)
        self.stopped = threading.Event()
        threading.Thread(target=_pump_commands, args=(pump, self.requests, self.responses, self.stopped),
                         daemon=True).start()
        self.requests.put_nowait(None)

    def take(self):
        """Return the commands ready now, or an empty list; raises when the pump failed."""
        try:
            commands, error = self.responses.get_nowait()
        except queue.Empty:
            return []
        if error is not None:
            raise ValueError("control pump failed") from error
        if commands is STOP:
            return STOP
        if not isinstance(commands, list):
            raise ValueError("invalid control commands")  # noqa: TRY004 - public error contract
        self.requests.put_nowait(None)
        return commands

    def close(self) -> None:
        self.stopped.set()


def _checked(commands: list[bytes], pending: bytearray) -> None:
    for command in commands:
        if not valid_command(command):
            raise ValueError("invalid control command")
        pending.extend(command)
        if len(pending) > _COMMAND_LIMIT:
            raise ValueError("control backlog exceeded")


def _supervise(process, stage: RunFolder, diagnostics, pump: Callable[[], list[bytes]]) -> int:
    deadline = time.monotonic() + _WALL_SECONDS
    pending = bytearray()
    commands = _Commands(pump)
    try:
        os.set_blocking(process.stdin.fileno(), False)
        return _supervise_loop(process, stage, diagnostics, deadline, pending, commands)
    finally:
        commands.close()


def _supervise_loop(process, stage, diagnostics, deadline, pending, commands):
    while True:
        if time.monotonic() >= deadline:
            raise ValueError("QEMU wall timeout")
        _check_outputs(stage)
        _check_diagnostics(diagnostics)
        status = process.poll()
        if status is not None:
            if pending:
                raise ValueError("control stream disconnected")
            return status
        ready = commands.take()
        if ready is STOP:
            return STOP
        _checked(ready, pending)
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


def _check_diagnostics(diagnostics) -> None:
    if os.fstat(diagnostics.fileno()).st_size > _DIAGNOSTIC_LIMIT:
        raise ValueError("diagnostic output limit exceeded")


def _command(root: Path, image: str, end_ns: int, run_id: str, store_label: str, cidfile: Path,
             *, realtime: bool = False, faults: str | None = None) -> list[str]:
    return [
        "docker", "run", "-i", "--pull", "never", "--cidfile", str(cidfile), "--name", container_name(run_id),
        "--label", "trace.firmware.run=" + run_id, "--label", "trace.firmware.store=" + store_label,
        "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--read-only", "--memory", "512m", "--pids-limit", "128", "--cpus", "2",
        "--ulimit", f"fsize={OUTPUT_LIMIT}:{OUTPUT_LIMIT}", "--shm-size", "16m",
        "--log-driver", "none", "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--mount", f"type=bind,src={root},dst=/work", "--entrypoint", "timeout",
        image, "--foreground", "-k", "5", str(_WALL_SECONDS + 10), "qemu-system-xtensa",
        *qemu_arguments("/work", end_ns, realtime=realtime, faults=faults),
    ]


def _read_container_id(cidfile: Path) -> str | None:
    try:
        identity = cidfile.read_text().strip()
    except FileNotFoundError:
        return None
    return identity if re.fullmatch(r"[0-9a-f]{64}", identity) else None


class DockerBackend:
    """Runs each firmware process in a Docker container of a pinned local image."""

    def __init__(self, image: str, store_label: str):
        if not isinstance(image, str) or not _IMAGE.fullmatch(image):
            raise ValueError("invalid trusted image tag")
        if not isinstance(store_label, str) or not _STORE_LABEL.fullmatch(store_label):
            raise ValueError("invalid store label")
        self.image = image
        self.store_label = store_label

    def ready(self) -> bool:
        try:
            _resolve(self.image, _environment())
        except ValueError:
            return False
        return True

    @contextmanager
    def stage(self, run_id: str, marker: RunFolder):
        """Docker reads and writes the marker folder itself, so it is the run's stage."""
        yield marker

    def execute(self, run_id: str, stage: RunFolder, end_ns: int, pump: Callable[[], list[bytes]],
                *, realtime: bool = False, faults: str | None = None) -> str:
        """Run one QEMU process, with at most one scheduled fault, and return its immutable Docker image ID."""
        _check_parameters(run_id, end_ns, pump)
        _validate_stage(stage)
        env = _environment()
        identity = _resolve(self.image, env)
        process = None
        cleanup_error = None
        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryFile() as diagnostics:
            cidfile = Path(temporary) / "cid"
            try:
                try:
                    process = subprocess.Popen(
                        _command(stage.path, identity, end_ns, run_id, self.store_label, cidfile, realtime=realtime,
                                 faults=faults),
                        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=diagnostics, env=env,
                    )
                    status = _supervise(process, stage, diagnostics, pump)
                    if status is not STOP and status:
                        raise ValueError("QEMU exited unsuccessfully")
                    _check_outputs(stage)
                    _check_diagnostics(diagnostics)
                    diagnostics.seek(0)
                    if (status is not STOP and end_marker(end_ns).encode()
                            not in diagnostics.read().split(b"\n")[:-1]):
                        raise ValueError("missing QEMU end marker")
                    if not all(_is_regular(stage, name) for name in OUTPUTS):
                        raise ValueError("missing QEMU output")
                finally:
                    if process is not None:
                        cleanup_error = self._cleanup(process, cidfile, run_id, env)
                    if cleanup_error:
                        raise ContainerCleanupError(cleanup_error)
            except (OSError, subprocess.SubprocessError) as error:
                raise ValueError("QEMU execution failed") from error
            if status is STOP:
                _check_outputs(stage)
                if not all(_is_regular(stage, name) for name in OUTPUTS):
                    raise ValueError("missing QEMU output")
        return identity

    def _cleanup(self, process, cidfile: Path, run_id: str, env: dict[str, str]) -> str | None:
        """Stop the client, remove the run's container (by ID from the cidfile, else by labels), and confirm it is gone."""
        error = None
        try:
            if process.poll() is None:
                process.kill()
            if process.wait(timeout=_DOCKER_SECONDS) != process.poll():
                error = "inconsistent process exit status"
            process.stdin.close()
        except (OSError, subprocess.SubprocessError):
            error = "process cleanup failed"
        try:
            identity = _read_container_id(cidfile)
            for container in [identity] if identity is not None else self._listed(run_id, env):
                if _remove(container, env) is not None:
                    return "container cleanup failed"
            if self._listed(run_id, env):
                return "container still exists"
        except (OSError, subprocess.SubprocessError, ValueError):
            return "container cleanup failed"
        return error

    def _listed(self, run_id: str | None, env: dict[str, str]) -> list[str]:
        """Container IDs of this store, of one run when `run_id` is given, found by labels. Raises if not listed."""
        command = ["docker", "ps", "-a", "--filter", "label=trace.firmware.store=" + self.store_label]
        if run_id is not None:
            command += ["--filter", "label=trace.firmware.run=" + run_id]
        result = subprocess.run(command + ["--format", "{{.ID}}"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                timeout=_DOCKER_SECONDS, env=env, check=False)
        if result.returncode:
            raise ValueError("container listing failed")
        identities = result.stdout.split()
        if any(not re.fullmatch(r"[0-9a-f]{12,64}", identity) for identity in identities):
            raise ValueError("invalid container identity")
        return identities

    def reap(self, run_id: str) -> bool:
        """Remove this store's containers of one run; False when that is not confirmed."""
        try:
            return all(_remove(identity, _environment()) is None for identity in self._listed(run_id, _environment()))
        except (OSError, subprocess.SubprocessError, ValueError):
            return False

    def containers(self) -> dict[str, str]:
        """This store's containers now, as {container ID: run ID}; empty when they cannot be listed."""
        try:
            result = subprocess.run(
                ["docker", "ps", "-a", "--filter", "label=trace.firmware.store=" + self.store_label,
                 "--format", '{{.ID}}\t{{.Label "trace.firmware.run"}}'],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                timeout=_DOCKER_SECONDS, env=_environment(), check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return {}
        if result.returncode:
            return {}
        rows = (line.partition("\t") for line in result.stdout.splitlines())
        return {identity: run_id for identity, _, run_id in rows if re.fullmatch(r"[0-9a-f]{12,64}", identity)}

    def reap_orphans(self, containers: dict[str, str], marked) -> None:
        """Remove those of `containers` whose run has no marker (left by an older version or a lost clean-up)."""
        env = _environment()
        for identity, run_id in containers.items():
            if run_id not in marked:
                try:
                    _remove(identity, env)
                except (OSError, subprocess.SubprocessError):
                    continue


def _remove(identity: str, env: dict[str, str]) -> str | None:
    """Remove one container by its ID; return None when it is gone or removed."""
    result = subprocess.run(
        ["docker", "rm", "-f", identity], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE, text=True, timeout=_DOCKER_SECONDS, env=env, check=False,
    )
    if result.returncode and "No such container" not in result.stderr:
        return result.stderr or "removal failed"
    return None


SERVICE_LOCK = "service.lock"
UNCONFIRMED = "service.unconfirmed"
# While this file exists, a run sent earlier may still be alive in the service: no connection is made for this long.
UNCONFIRMED_SECONDS = emulator_service.LONGEST_LIFE_SECONDS
_DRAIN_SECONDS = emulator_service.STOP_SECONDS + 2
_TERM_DRAIN_SECONDS = 5
_EOF_GRACE_SECONDS = 1
_CONNECT_SECONDS = 5
_PING_SECONDS = 2
_BUSY_SECONDS = 15
_BUSY_RETRY_SECONDS = 0.5


class _Exchange:
    """How far one run got with the service: whether anything was sent, and its connection."""

    def __init__(self):
        self.sent = False
        self.connection = None


def _drain(connection: socket.socket, seconds: float) -> bool:
    """Say that no more input is coming and read to end-of-file, discarding; False when that is not in time.

    The connection is closed only at end-of-file, so a second attempt cannot mistake a closed descriptor for one.
    The pause covers a service that died: the kernel closes its files just before it ends the other processes.
    """
    try:
        connection.shutdown(socket.SHUT_WR)
    except OSError:
        pass
    deadline = time.monotonic() + seconds
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            connection.settimeout(remaining)
            if not connection.recv(emulator_service.MAX_LINE):
                break
    except ConnectionResetError:
        pass  # The service closed its end with some of our input unread.
    except OSError:
        return False
    connection.close()
    time.sleep(_EOF_GRACE_SECONDS)
    return True


@contextmanager
def _private_directory(path: Path):
    descriptor = emulator_service.open_private_directory(path)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


class _Staged(RunFolder):
    """A run folder on the shared volume: staged under a temporary name, published before the run starts."""

    def __init__(self, descriptor: int, path: Path, root: int, staging: str, final: str):
        super().__init__(descriptor, path)
        self.root, self.staging, self.final = root, staging, final

    def publish(self) -> None:
        os.rename(self.staging, self.final, src_dir_fd=self.root, dst_dir_fd=self.root)


def _receive(connection: socket.socket) -> bytes | None:
    """What the service has sent so far: None when nothing is ready, an error when it has closed."""
    try:
        chunk = connection.recv(emulator_service.MAX_LINE)
    except BlockingIOError:
        return None
    if not chunk:
        raise ValueError("emulator disconnected")
    return chunk


def _take_line(buffer: bytearray) -> bytes:
    """Remove and return the first whole line; bytes after it stay in `buffer` for the next reader."""
    end = buffer.index(b"\n")
    line = bytes(buffer[:end + 1])
    del buffer[:end + 1]
    return line


def _first_line(connection: socket.socket, buffer: bytearray) -> bytes:
    deadline = time.monotonic() + _CONNECT_SECONDS
    while b"\n" not in buffer:
        if len(buffer) > emulator_service.MAX_LINE:
            raise ValueError("emulator line too long")
        chunk = emulator_service.receive(connection, deadline)
        if not chunk:
            raise ValueError("emulator disconnected")
        buffer.extend(chunk)
    return _take_line(buffer)


def _service_run(connection: socket.socket, stage: RunFolder, pump: Callable[[], list[bytes]],
                 buffer: bytearray) -> dict:
    """Send control lines and wait for the service's one answer, within the wall limit."""
    commands = _Commands(pump)
    pending = bytearray()
    deadline = time.monotonic() + _WALL_SECONDS
    connection.setblocking(False)
    try:
        while True:
            if time.monotonic() >= deadline:
                raise ValueError("QEMU wall timeout")
            _check_outputs(stage)
            ready = commands.take()
            if ready is STOP:
                return STOP
            _checked(ready, pending)
            if pending:
                try:
                    del pending[:connection.send(pending)]
                except BlockingIOError:
                    pass
            if b"\n" not in buffer:
                received = _receive(connection)
                if received is not None:
                    buffer.extend(received)
                if b"\n" not in buffer and len(buffer) > emulator_service.MAX_LINE:
                    raise ValueError("emulator line too long")
            if b"\n" in buffer:
                line = _take_line(buffer)
                if buffer:
                    raise ValueError("data after emulator answer")
                return emulator_service.decode(line)
            time.sleep(0.02)
    finally:
        commands.close()


class ServiceBackend:
    """Runs each firmware process in the emulator service, over its control socket (trace.emulator/1)."""

    def __init__(self, directory: Path, binary: Path, store_root: Path):
        self.directory = Path(directory)
        self.binary = Path(binary)
        self._store_root = Path(store_root)
        self._unconfirmed = self._store_root / "firmware-workers" / UNCONFIRMED
        self._blocked_since = None
        self._lock = None
        self._digest_key = None
        self._digest = None

    @classmethod
    def from_environment(cls, store_root: Path) -> "ServiceBackend":
        return cls(os.environ.get("TRACE_EMULATOR_DIR") or emulator_service.VOLUME, emulator_service.BINARY, store_root)

    def _exclusive(self) -> bool:
        """Hold the store's service lock: one worker per volume. Tried without waiting until it is taken."""
        if self._lock is not None:
            return True
        directory = self._store_root / "firmware-workers"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(directory / SERVICE_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            return False
        self._lock = descriptor
        return True

    def close(self) -> None:
        """Release the service lock; it is also released when the object is discarded."""
        if self._lock is not None:
            os.close(self._lock)
            self._lock = None

    def __del__(self):
        self.close()

    def own_digest(self) -> str:
        """The SHA-256 of the QEMU binary in this image, recomputed only when the file changes."""
        info = os.stat(self.binary)
        key = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        if key != self._digest_key:
            self._digest = emulator_service.digest_file(self.binary)
            self._digest_key = key
        return self._digest

    def _connect(self, seconds: float) -> socket.socket:
        path = self.directory / emulator_service.SOCKET
        if not stat.S_ISSOCK(os.lstat(path).st_mode):
            raise ValueError("control socket is not a socket")
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.settimeout(seconds)
            connection.connect(str(path))
        except BaseException:
            connection.close()
            raise
        return connection

    def _blocked(self) -> bool:
        """An earlier run may still live in the service: wait out its longest life, counted from when this was first seen.

        The file's own time is not used, because the system clock can jump.
        """
        try:
            os.lstat(self._unconfirmed)
        except FileNotFoundError:
            return False
        now = time.monotonic()
        if self._blocked_since is None:
            self._blocked_since = now
        if now - self._blocked_since < UNCONFIRMED_SECONDS:
            return True
        self._unmark()
        return False

    def _mark(self) -> None:
        """Record, before the run is published, that the service may be running it."""
        self._blocked_since = None
        flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
        os.close(os.open(self._unconfirmed, flags, 0o600))

    def _unmark(self) -> None:
        self._blocked_since = None
        with suppress(FileNotFoundError):
            os.unlink(self._unconfirmed)

    def _settle(self, state: _Exchange, seconds: float) -> None:
        """Forget the run only once its connection has reached end-of-file."""
        if not state.sent:
            self._unmark()
            return
        try:
            if not _drain(state.connection, seconds):
                return
        finally:
            state.connection.close()
        self._unmark()

    def ready(self) -> bool:
        try:
            if not self._exclusive() or self._blocked():
                return False
            digest = self.own_digest()
            with self._connect(_PING_SECONDS) as connection:
                connection.sendall(emulator_service.encode({"schema": emulator_service.SCHEMA, "ping": True}))
                answer = emulator_service.decode(emulator_service.read_line(connection, _PING_SECONDS))
        except (OSError, ValueError):
            return False
        supports = answer.get("supports")
        expected = {"emulator": emulator_service.EMULATOR, "chip": emulator_service.CHIP, "sha256": digest}
        return (set(answer) == {"ready", "supports"} and answer["ready"] is True
                and type(supports) is list and expected in supports)

    @contextmanager
    def stage(self, run_id: str, marker: RunFolder):
        """Stage the run on the volume: everything but a live socket is removed first, then the folder is created."""
        if not self._exclusive():
            raise ValueError("another firmware worker holds the service lock")
        staging = ".new-" + run_id
        with _private_directory(self.directory) as root:
            emulator_service.clear_entries(root, keep_sockets=True)
            os.mkdir(staging, 0o700, dir_fd=root)
            try:
                descriptor = open_child(root, staging)
            except BaseException:
                emulator_service.remove_entry(root, staging)
                raise
            folder = _Staged(descriptor, self.directory / run_id, root, staging, run_id)
            try:
                yield folder
            finally:
                os.close(descriptor)
                emulator_service.remove_entry(root, staging)
                emulator_service.remove_entry(root, run_id)

    def _accepted(self, run_id: str, end_ns: int, digest: str, state: _Exchange,
                  *, realtime: bool = False) -> bytearray:
        request = {"schema": emulator_service.SCHEMA, "run": run_id, "emulator": emulator_service.EMULATOR,
                   "chip": emulator_service.CHIP, "params": {"end_ns": end_ns}}
        if realtime:
            request["params"]["realtime"] = True
        deadline = time.monotonic() + _BUSY_SECONDS
        while True:
            connection = self._connect(_CONNECT_SECONDS)
            self._mark()
            buffer = bytearray()
            state.connection, state.sent = connection, True
            connection.sendall(emulator_service.encode(request))
            answer = emulator_service.decode(_first_line(connection, buffer))
            if set(answer) == {"accepted", "sha256"} and answer["accepted"] is True:
                if answer["sha256"] != digest:
                    raise ValueError("emulator binary differs")
                return buffer
            if (answer == {"refused": "busy"} and time.monotonic() < deadline
                    and _drain(connection, _CONNECT_SECONDS)):
                time.sleep(_BUSY_RETRY_SECONDS)
                continue
            raise ValueError("emulator refused the run")

    def execute(self, run_id: str, stage: RunFolder, end_ns: int, pump: Callable[[], list[bytes]],
                *, realtime: bool = False) -> str:
        """Run one QEMU process in the service; return its binary's identity when the run is complete."""
        _check_parameters(run_id, end_ns, pump)
        if not isinstance(stage, _Staged):
            raise ValueError("invalid stage")  # noqa: TRY004 - public error contract
        try:
            digest = self.own_digest()
            self._mark()
        except OSError as error:
            raise ValueError("QEMU execution failed") from error
        state = _Exchange()
        try:
            stage.publish()
            buffer = self._accepted(run_id, end_ns, digest, state, realtime=realtime)
            answer = _service_run(state.connection, stage, pump, buffer)
        except SystemExit:
            self._settle(state, _TERM_DRAIN_SECONDS)
            raise
        except OSError as error:
            self._settle(state, _DRAIN_SECONDS)
            raise ValueError("QEMU execution failed") from error
        except BaseException:
            self._settle(state, _DRAIN_SECONDS)
            raise
        self._settle(state, _DRAIN_SECONDS)
        if answer is STOP:
            if self._unconfirmed.exists():
                raise ValueError("QEMU cleanup not confirmed")
            _check_outputs(stage)
            if not all(_is_regular(stage, name) for name in OUTPUTS):
                raise ValueError("missing QEMU output")
            return "emulator:" + digest
        if set(answer) != {"exit", "ended"} or type(answer["exit"]) is not int or answer["exit"] != 0:
            raise ValueError("QEMU exited unsuccessfully")
        if answer["ended"] != "complete":
            raise ValueError("QEMU did not complete")
        if not all(_is_regular(stage, name) for name in OUTPUTS):
            raise ValueError("missing QEMU output")
        return "emulator:" + digest

    def containers(self) -> dict[str, str]:
        """The service's container is not the worker's to manage."""
        return {}

    def reap_orphans(self, containers: dict[str, str], marked) -> None:
        """Nothing to do: the service's volume is cleared before each run."""

    def reap(self, run_id: str) -> bool:
        """Remove this run's folders from the volume; False when that is not confirmed."""
        try:
            with _private_directory(self.directory) as root:
                return all([emulator_service.remove_entry(root, ".new-" + run_id),
                            emulator_service.remove_entry(root, run_id)])
        except OSError:
            return False
