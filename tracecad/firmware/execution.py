"""Firmware QEMU back ends: a Docker container for source checkouts, the emulator service in the stack."""

import ctypes
import fcntl
import os
import queue
import re
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol

from tracecad.esp32.emulator import Launch, arguments
from tracecad.firmware import emulator_service, kisi
from tracecad.sim.allowance import TICK_S, Allowance, Course, Ended, Reached
from tracecad.sim.host import machine_cores, memory_bytes

_WALL_SECONDS = 120
_DOCKER_SECONDS = 10
OUTPUT_LIMIT = 16 * 1024 * 1024
_DIAGNOSTIC_LIMIT = 1024 * 1024
_COMMAND_LIMIT = 4096
_ALIVE_SECONDS = 0.2
_LOOK_SECONDS = 0.02
_GUARD = Path(__file__).with_name("guard.sh")
_KILLED = 128 + 9  # What a shell answers for a command that SIGKILL ended.
_IMAGE = re.compile(r"[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9._-]+)?", re.ASCII)
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}", re.ASCII)
_RUN_ID = re.compile(r"[0-9a-f]{32}", re.ASCII)
_STORE_LABEL = re.compile(r"[0-9a-f]{64}", re.ASCII)
_COMMAND = re.compile(rb"I (?:0|[1-9][0-9]?) [01]\n", re.ASCII)
OUTPUTS = ("tap.txt", "lab.events", "uart.log")
STOP = object()
INPUTS = ("flash.bin", "efuse.bin", "lab.script")
CLOCK = "lab.clock"
_PAUSES = "lab.pauses"  # How many pauses the guard of a local container has confirmed.
_FALLOC_KEEP_SIZE, _FALLOC_PUNCH_HOLE = 1, 2
_CLOCK_BYTES = 8
_PAUSES_BYTES = 20
_NEVER = "0001-01-01T00:00:00Z"  # When a container started that did not, in the words of Docker.
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_WRITE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class ContainerCleanupError(ValueError):
    pass


class OldImage(ValueError):
    """The emulator cannot run what users ask for now. The text is for people."""

    def __init__(self):
        super().__init__("This emulator image is older than Trace. Build it again.")


class EmulatorAllowance(Allowance, Protocol):
    """What a user's run may use. All of it is called by the thread that ticks.

    A tick before `accepted` only asks whether the run is to end: it has no emulator yet.
    """

    def launched(self) -> None:
        """A local container was asked for. Until `accepted` it may still turn out that it never starts."""

    def accepted(self, engine: str) -> None:
        """The emulator with this identity, as `execute` returns it, has taken the run. Called once."""

    def stands_still(self) -> None:
        """No thread of the emulator works any more, for the pause of the last tick. Called once for each pause that holds."""

    def emulator_ended(self) -> None:
        """The emulator has ended by itself and is cleaned up now. Called at most once."""


LIVE, LONG, SHORT, QUALIFICATION, IMPEDANCE = "live", "long", "short", "qualification", "impedance"
_USERS_RUNS = frozenset({LIVE, LONG, SHORT})
_MOST_LOCAL_PLACES = 6
_FIRST_PLACE = "service"  # Whoever has its lock is the one worker of the store.


@dataclass(frozen=True)
class Place:
    """One emulator: the folder that its service shares with this process, and the kinds of work that it serves."""

    name: str  # Also of its lock files.
    folder: Path
    serves: frozenset[str]


def places(folders: Sequence[Path]) -> tuple[Place, ...]:
    """The emulators by their position, so that the worker and kisi's client agree without asking each other."""
    return tuple(Place(_FIRST_PLACE if index == 0 else f"service-{index + 1}", Path(folder), serves)
                 for index, (folder, serves) in enumerate(zip(folders, _served(len(folders)), strict=True)))


def _served(count: int) -> list[frozenset[str]]:
    checked, short = frozenset({QUALIFICATION, IMPEDANCE}), frozenset({SHORT})
    if count == 1:
        return [_USERS_RUNS | checked]
    if count == 2:
        return [_USERS_RUNS, checked]
    own = [short, checked] if count < 6 else [short, frozenset({QUALIFICATION}), frozenset({IMPEDANCE})]
    return [_USERS_RUNS] * (count - len(own)) + own


def service_places() -> tuple[Place, ...]:
    """The places that TRACE_EMULATOR_DIR names, separated by colons."""
    named = os.environ.get("TRACE_EMULATOR_DIR") or emulator_service.VOLUME
    return places([Path(folder) for folder in named.split(":") if folder])


def local_places() -> tuple[Place, ...]:
    """The runs that a local worker may have side by side in Docker: one for each GiB of memory."""
    return places([Path()] * max(1, min(_MOST_LOCAL_PLACES, memory_bytes() >> 30)))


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


def user_arguments(root: str, end_ns: int, *, realtime: bool = False, clock: str | None = None) -> list[str]:
    """QEMU arguments for a run of a user, which may last longer and shows its chip time in the file `clock`."""
    if type(end_ns) is not int or not 1 <= end_ns <= emulator_service.LONGEST_NS:
        raise ValueError("end_ns out of range")
    qemu = qemu_arguments(root, 1, realtime=realtime)
    qemu[qemu.index("-machine") + 1] = f"esp32,trace-end-ns={end_ns}"
    return qemu + (["-global", f"driver=esp32.gpio,property=lab-clock,value={clock}"] if clock else [])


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
        self.end_ns = emulator_service.LONGEST_NS  # Of the run. No clock shows more.
        self._clock_ns = None

    def clock(self) -> int | None:
        """The chip time of a user's run in nanoseconds, which never falls. None before the emulator shows it.

        What happened before that time is already in the outputs. A file that shows no possible time is no new reading.
        """
        data = self._start_of(CLOCK, _CLOCK_BYTES + 1)
        at_ns = int.from_bytes(data, "little")
        if len(data) == _CLOCK_BYTES and at_ns <= self.end_ns:
            self._clock_ns = max(self._clock_ns or 0, at_ns)
        return self._clock_ns

    def confirmed_pauses(self) -> int:
        """How many pauses the guard of a local container has seen to hold."""
        said = self._start_of(_PAUSES, _PAUSES_BYTES).strip()
        return int(said) if said.isdigit() else 0

    def _start_of(self, name: str, size: int) -> bytes:
        try:
            with self.open(name) as source:
                return source.read(size)
        except FileNotFoundError:
            return b""

    def forget(self, name: str, offset: int) -> None:
        """Say that nobody needs the first `offset` bytes of an output again."""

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


def _check_parameters(run_id: str, end_ns: int, pump, longest_ns: int = emulator_service.END_NS_LIMIT) -> None:
    if type(end_ns) is not int or not 1 <= end_ns <= longest_ns or not callable(pump):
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
        if isinstance(error, Ended):
            raise error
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


class _Control:
    """The lines to a user's run and, from a thread of its own, its sign of life. That thread touches no database.

    A line that cannot be written is no error here: how the run ended says more.
    """

    def __init__(self, write: Callable[[bytes], int]):
        self._write = write
        self._outgoing = bytearray()
        self._lock = threading.Lock()
        self._closed = threading.Event()
        threading.Thread(target=self._keep_alive, daemon=True).start()

    def send(self, lines: bytes) -> None:
        with self._lock:
            self._outgoing.extend(lines)
            if len(self._outgoing) > _COMMAND_LIMIT:
                raise ValueError("control backlog exceeded")
            self._flush()

    def close(self) -> None:
        """Nothing is written after this returns."""
        with self._lock:
            self._closed.set()

    def _keep_alive(self) -> None:
        while not self._closed.wait(_ALIVE_SECONDS):
            with self._lock:
                if not self._closed.is_set():
                    if not self._outgoing:
                        self._outgoing.extend(emulator_service.ALIVE)
                    self._flush()

    def _flush(self) -> None:
        with suppress(OSError):
            while self._outgoing:
                del self._outgoing[:self._write(self._outgoing)]


class _Attendance:
    """Stays with a user's run from its acceptance to its end: hands on its turns and commands, and says how far it is."""

    def __init__(self, stage: RunFolder, end_ns: int, allowance: EmulatorAllowance, engine: str, *, realtime: bool):
        self.course = Course(allowance)
        self._engine = engine
        self._allowance = allowance
        self._stage, self._end_ns = stage, end_ns
        stage.end_ns = end_ns
        # The clock of a sleeping chip follows real time and would jump after a pause.
        self._can_pause = not realtime
        self._works = True
        self._pauses = 0
        self._awaits_standstill = False
        self.has_started = False

    def launched(self) -> None:
        """Say that a container was asked for, whose start shows later."""
        self._allowance.launched()

    def started(self) -> None:
        self.has_started = True
        self._allowance.accepted(self._engine)

    def follow(self, write: Callable[[bytes], int], pump: Callable[[], list[bytes]], ended: Callable[[], object | None],
               confirmed_pauses: Callable[[], int]):
        """Return what `ended` says once it is not None. The allowance and the pump may raise Ended before that."""
        control, commands = _Control(write), _Commands(pump)
        next_tick = time.monotonic()
        try:
            while (answer := ended()) is None:
                if time.monotonic() >= next_tick:
                    self._tick(control)
                    next_tick = time.monotonic() + TICK_S
                # Each pause has one answer, so a late one of an earlier pause does not count for this one.
                if self._awaits_standstill and confirmed_pauses() == self._pauses:
                    self._awaits_standstill = False
                    self._allowance.stands_still()
                self._hand_on(commands.take(), control)
                time.sleep(_LOOK_SECONDS)
            self._allowance.emulator_ended()
            self._look()
            return answer
        finally:
            commands.close()
            control.close()

    def _look(self) -> None:
        at_ns = self._stage.clock()
        if at_ns is not None:
            self.course.reach(Reached("s", at_ns / 1e9, self._end_ns / 1e9, min(1.0, at_ns / self._end_ns)))

    def _tick(self, control: _Control) -> None:
        self._look()
        works = self.course.tick(can_pause=self._can_pause)
        if works != self._works:
            control.send(emulator_service.CONTINUE if works else emulator_service.PAUSE)
            self._works, self._awaits_standstill = works, not works
            self._pauses += not works

    @staticmethod
    def _hand_on(commands, control: _Control) -> None:
        if commands is STOP:
            raise ValueError("invalid control commands")
        lines = bytearray()
        _checked(commands, lines)
        if lines:
            control.send(bytes(lines))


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


def _container(root: Path, run_id: str, store_label: str, cidfile: Path, limits: Sequence[str] = ()) -> list[str]:
    """`docker run` up to its entry point: one sandbox for every run, with further `limits` for evidence."""
    return [
        "docker", "run", "-i", "--pull", "never", "--cidfile", str(cidfile), "--name", container_name(run_id),
        "--label", "trace.firmware.run=" + run_id, "--label", "trace.firmware.store=" + store_label,
        "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--read-only", "--memory", "512m", "--pids-limit", "128", "--cpus", "2",
        *limits, "--shm-size", "16m",
        "--log-driver", "none", "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--mount", f"type=bind,src={root},dst=/work", "--entrypoint",
    ]


def _command(root: Path, image: str, end_ns: int, run_id: str, store_label: str, cidfile: Path,
             *, realtime: bool = False, faults: str | None = None) -> list[str]:
    limits = ["--ulimit", f"fsize={OUTPUT_LIMIT}:{OUTPUT_LIMIT}"]
    return [
        *_container(root, run_id, store_label, cidfile, limits), "timeout",
        image, "--foreground", "-k", "5", str(_WALL_SECONDS + 10), "qemu-system-xtensa",
        *qemu_arguments("/work", end_ns, realtime=realtime, faults=faults),
    ]


def _user_command(root: Path, image: str, end_ns: int, run_id: str, store_label: str, cidfile: Path,
                  *, realtime: bool = False) -> list[str]:
    """The guard is handed over as text, because the image may be the emulator alone."""
    return [
        *_container(root, run_id, store_label, cidfile), "sh",
        image, "-c", _GUARD.read_text(encoding="ascii"), "guard", "qemu-system-xtensa",
        *user_arguments("/work", end_ns, realtime=realtime, clock=f"/tmp/{CLOCK}"),
    ]


def _longest(allowance: EmulatorAllowance | None) -> int:
    return emulator_service.END_NS_LIMIT if allowance is None else emulator_service.LONGEST_NS


def _evidence_status(process, stage: RunFolder, diagnostics, pump, end_ns: int):
    status = _supervise(process, stage, diagnostics, pump)
    if status is not STOP and status:
        raise ValueError("QEMU exited unsuccessfully")
    _check_outputs(stage)
    _check_diagnostics(diagnostics)
    if status is not STOP:
        _check_end_marker(diagnostics, end_ns)
    return status


def _user_status(process, stage: RunFolder, diagnostics, pump, end_ns: int, attendance: _Attendance) -> int:
    os.set_blocking(process.stdin.fileno(), False)

    def ended() -> int | None:
        _check_diagnostics(diagnostics)
        if not attendance.has_started and any(stage.stat(name) is not None for name in OUTPUTS):
            attendance.started()
        return process.poll()

    attendance.launched()
    status = attendance.follow(lambda lines: os.write(process.stdin.fileno(), lines), pump, ended, stage.confirmed_pauses)
    _check_diagnostics(diagnostics)
    if status == _KILLED:
        raise attendance.course.ended("MEMORY")
    diagnostics.seek(0)
    if status and emulator_service.OLD_IMAGE_WORD in diagnostics.read():
        raise OldImage
    if status:
        raise ValueError("QEMU exited unsuccessfully")
    _check_end_marker(diagnostics, end_ns)
    return status


def _check_end_marker(diagnostics, end_ns: int) -> None:
    diagnostics.seek(0)
    if end_marker(end_ns).encode() not in diagnostics.read().split(b"\n")[:-1]:
        raise ValueError("missing QEMU end marker")


def _read_container_id(cidfile: Path) -> str | None:
    try:
        identity = cidfile.read_text().strip()
    except FileNotFoundError:
        return None
    return identity if re.fullmatch(r"[0-9a-f]{64}", identity) else None


def _has_started(cidfile: Path, env: dict[str, str]) -> bool:
    """Whether Docker says that the container ever started. Without an answer in time nothing shows that it did."""
    identity = _read_container_id(cidfile)
    if identity is None:
        return False
    try:
        result = subprocess.run(
            ["docker", "inspect", "--type", "container", "--format", "{{.State.StartedAt}}", identity],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=_DOCKER_SECONDS, env=env, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    started = result.stdout.strip()
    return result.returncode == 0 and bool(started) and started != _NEVER


class DockerBackend:
    """Runs each firmware process in a Docker container of a pinned local image.

    A worker names the root of the store that it serves. Who runs evidence outside of a store has none.
    """

    def __init__(self, image: str, store_label: str, store_root: Path | None = None):
        if not isinstance(image, str) or not _IMAGE.fullmatch(image):
            raise ValueError("invalid trusted image tag")
        if not isinstance(store_label, str) or not _STORE_LABEL.fullmatch(store_label):
            raise ValueError("invalid store label")
        self.image = image
        self.store_label = store_label
        self._hold = _Hold(store_root, _FIRST_PLACE) if store_root is not None else None

    def hold(self) -> bool:
        """Keep the store for this worker, by the lock that a worker with the emulator service takes first, too."""
        if self._hold is None:
            raise ValueError("a worker needs the root of its store")
        return self._hold.take()

    def close(self) -> None:
        if self._hold is not None:
            self._hold.release()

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
                *, realtime: bool = False, faults: str | None = None, allowance: EmulatorAllowance | None = None) -> str:
        """Run one QEMU process, with at most one scheduled fault, and return its immutable Docker image ID."""
        if allowance is not None and faults is not None:
            raise ValueError("scheduled faults are for evidence")
        _check_parameters(run_id, end_ns, pump, _longest(allowance))
        _validate_stage(stage)
        env = _environment()
        identity = _resolve(self.image, env)
        process = None
        cleanup_error = None
        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryFile() as diagnostics:
            cidfile = Path(temporary) / "cid"
            if allowance is None:
                command = _command(stage.path, identity, end_ns, run_id, self.store_label, cidfile, realtime=realtime,
                                   faults=faults)
            else:
                command = _user_command(stage.path, identity, end_ns, run_id, self.store_label, cidfile, realtime=realtime)
            try:
                try:
                    process = subprocess.Popen(
                        command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=diagnostics, env=env,
                    )
                    if allowance is None:
                        status = _evidence_status(process, stage, diagnostics, pump, end_ns)
                    else:
                        attendance = _Attendance(stage, end_ns, allowance, identity, realtime=realtime)
                        try:
                            status = _user_status(process, stage, diagnostics, pump, end_ns, attendance)
                        except Ended as ended:
                            if ended.code == "LIMIT" and not (attendance.has_started or _has_started(cidfile, env)):
                                raise ValueError("the container did not start") from None
                            raise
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


# Each place has three files in the store, named after it. `.lock` is held by the worker that serves it. `.turn` is held by
# whoever uses its volume and service: a firmware run from its stage on, or one request for kisi. While `.unconfirmed`
# exists, a run sent earlier may still be alive in the service: no connection is made for this long.
UNCONFIRMED_SECONDS = emulator_service.LONGEST_LIFE_SECONDS
_DRAIN_SECONDS = emulator_service.STOP_SECONDS + 2
_TERM_DRAIN_SECONDS = 5
_EOF_GRACE_SECONDS = 1
_CONNECT_SECONDS = 5
_PING_SECONDS = 2
_BUSY_SECONDS = 15
_BUSY_RETRY_SECONDS = 0.5
_TURN_RETRY_SECONDS = 0.2
_RESTART_SECONDS = 45
_KISI_SECONDS = kisi.Limits().seconds + emulator_service.STOP_SECONDS + 5
# How long a firmware run may wait for the request of kisi that is in progress, and for the service's restart after it.
_LENT_SECONDS = _KISI_SECONDS + _DRAIN_SECONDS + _RESTART_SECONDS


# What a user's run says at its end in the words of the service, and the code of Ended for it.
_ENDED_BY = {"memory": "MEMORY", "output-limit": "OUTPUT"}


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


def _punch_hole(descriptor: int, length: int) -> None:
    """Free the first bytes of a file. Only Linux can, and only there does the service have a volume of its own."""
    if sys.platform != "linux":
        return
    libc = ctypes.CDLL(None, use_errno=True)
    libc.fallocate.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_int64, ctypes.c_int64)
    if libc.fallocate(descriptor, _FALLOC_KEEP_SIZE | _FALLOC_PUNCH_HOLE, 0, length):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


class _Staged(RunFolder):
    """A run folder on the shared volume: staged under a temporary name, published before the run starts."""

    def __init__(self, descriptor: int, path: Path, root: int, staging: str, final: str):
        super().__init__(descriptor, path)
        self.root, self.staging, self.final = root, staging, final

    def forget(self, name: str, offset: int) -> None:
        """Give the volume the room back while QEMU goes on writing: the file keeps its size and gets a hole.

        From the start each time, because a page is only freed when one call covers it.
        """
        if offset <= 0:
            return
        descriptor = os.open(name, os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=self.descriptor)
        try:
            _punch_hole(descriptor, offset)
        finally:
            os.close(descriptor)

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


def _receive_line(connection: socket.socket, buffer: bytearray) -> None:
    """Receive once more unless `buffer` already holds a whole line."""
    if b"\n" not in buffer:
        received = _receive(connection)
        if received is not None:
            buffer.extend(received)


def _final_answer(connection: socket.socket, buffer: bytearray) -> dict | None:
    """The service's one answer after acceptance, or None while it has not come."""
    _receive_line(connection, buffer)
    return _only_answer(buffer)


def _only_answer(buffer: bytearray) -> dict | None:
    if b"\n" not in buffer:
        if len(buffer) > emulator_service.MAX_LINE:
            raise ValueError("emulator line too long")
        return None
    line = _take_line(buffer)
    if buffer:
        raise ValueError("data after emulator answer")
    return emulator_service.decode(line)


class _UserAnswers:
    """What the service says during a user's run: a line for each pause that holds, and at last its one answer."""

    def __init__(self, connection: socket.socket, buffer: bytearray):
        self._connection, self._buffer = connection, buffer
        self._confirmed_pauses = 0

    def confirmed_pauses(self) -> int:
        return self._confirmed_pauses

    def final(self) -> dict | None:
        _receive_line(self._connection, self._buffer)
        while self._buffer.startswith(emulator_service.STANDS_STILL):
            del self._buffer[:len(emulator_service.STANDS_STILL)]
            self._confirmed_pauses += 1
        return _only_answer(self._buffer)


def _attended_run(connection: socket.socket, pump: Callable[[], list[bytes]], buffer: bytearray,
                  attendance: _Attendance) -> dict:
    connection.setblocking(False)
    answers = _UserAnswers(connection, buffer)
    attendance.started()
    answer = attendance.follow(connection.send, pump, answers.final, answers.confirmed_pauses)
    reason = _reason(answer)
    if reason in _ENDED_BY:
        raise attendance.course.ended(_ENDED_BY[reason])
    if reason == emulator_service.OLD_IMAGE:
        raise OldImage
    return answer


def _reason(answer: dict) -> str | None:
    """Why QEMU failed, if the whole answer fits that. SIGKILL and other signals leave no exit code."""
    if set(answer) != {"exit", "ended"} or type(answer["ended"]) is not str:
        return None
    code, reason = answer["exit"], answer["ended"]
    has_failed = code is None or (type(code) is int and code != 0 and reason != "memory")
    return reason if has_failed else None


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
            answer = _final_answer(connection, buffer)
            if answer is not None:
                return answer
            time.sleep(0.02)
    finally:
        commands.close()


def _lock_directory(store_root: Path) -> Path:
    directory = store_root / "firmware-workers"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def _try_lock(path: Path) -> int | None:
    """Take a lock without waiting; its descriptor holds it. None when another holds it."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        return None
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


class _Hold:
    """The lock of a place in the store, kept by one worker until `release` or the end of its process."""

    def __init__(self, store_root: Path, place_name: str):
        self._store_root = Path(store_root)
        self._file = f"{place_name}.lock"
        self._descriptor: int | None = None

    def take(self) -> bool:
        """Whether this worker has it. Never waits."""
        if self._descriptor is None:
            self._descriptor = _try_lock(_lock_directory(self._store_root) / self._file)
        return self._descriptor is not None

    def release(self) -> None:
        if self._descriptor is not None:
            os.close(self._descriptor)
            self._descriptor = None

    def __del__(self):
        self.release()


_INTERLOCKED = (QUALIFICATION, IMPEDANCE)
_YIELD_SECONDS = 3
_INTERLOCK, _WENT_LAST = "interlock.lock", "interlock.last"


class Interlock:
    """Qualification and impedance, begun by two processes: both at once, or with `exclusive` one after the other.

    The kernel frees what a process held when it dies.
    """

    def __init__(self, store_root: Path, exclusive: bool):
        self._store_root = Path(store_root)
        self._exclusive = exclusive
        self._yields_since: float | None = None

    def enter(self, kind: str) -> int | None:
        """The descriptor that holds the turn until it is closed. None while the other kind works, or is let in first.

        Ask only when everything else is ready to begin: whoever went last lets the other begin for 3 s from then on.
        """
        with self._guarded() as directory:
            if self._exclusive and (any(self._held(directory, other) for other in _INTERLOCKED if other != kind)
                                    or self._yields(directory, kind)):
                return None
            turn = _try_lock(directory / f"{kind}.lock")
            if turn is not None:
                try:
                    (directory / _WENT_LAST).write_text(kind)
                except BaseException:
                    os.close(turn)
                    raise
                self._yields_since = None
            return turn

    def works(self, kind: str) -> bool:
        with self._guarded() as directory:
            return self._held(directory, kind)

    @contextmanager
    def _guarded(self):
        """Only one process at a time looks and takes. Nobody waits for anything while holding this."""
        directory = _lock_directory(self._store_root)
        guard = os.open(directory / _INTERLOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(guard, fcntl.LOCK_EX)
            yield directory
        finally:
            os.close(guard)

    @staticmethod
    def _held(directory: Path, kind: str) -> bool:
        turn = _try_lock(directory / f"{kind}.lock")
        if turn is None:
            return True
        os.close(turn)
        return False

    def _yields(self, directory: Path, kind: str) -> bool:
        try:
            went_last = (directory / _WENT_LAST).read_text()
        except FileNotFoundError:
            return False
        if went_last != kind:
            return False
        now = time.monotonic()
        if self._yields_since is None:
            self._yields_since = now
        return now - self._yields_since < _YIELD_SECONDS


class ServiceBackend:
    """Runs each firmware process in the emulator service, over its control socket (trace.emulator/1)."""

    def __init__(self, place: Place, binary: Path, store_root: Path):
        self.place = place
        self.directory = place.folder
        self.binary = Path(binary)
        self._store_root = Path(store_root)
        self._unconfirmed = self._store_root / "firmware-workers" / f"{place.name}.unconfirmed"
        self._blocked_since = None
        self._hold = _Hold(self._store_root, place.name)
        # Whether the last answer of `ready` was given for a service that kisi had, and that restarts after it.
        self._ready_while_lent = False
        self._digest_key = None
        self._digest = None

    def hold(self) -> bool:
        """Keep this place for this worker, whether its service answers or not. False while another worker has it.

        Never waits. The lock is held until `close` or the end of the process."""
        return self._hold.take()

    def try_turn(self) -> int | None:
        """The descriptor that holds the volume and the service, or None while someone else has them."""
        return _try_lock(_lock_directory(self._store_root) / f"{self.place.name}.turn")

    def _lent(self) -> bool:
        """Whether kisi has the service now. This worker is not in a run when it asks, so nobody else can."""
        turn = self.try_turn()
        if turn is None:
            return True
        os.close(turn)
        return False

    def _take_turn(self) -> int:
        """Wait for the request of kisi that is in progress, then for the service that restarts after it.

        Kisi may also have ended since `ready` was asked. The turn is free then, but the service may still be away.
        """
        turn = self.try_turn()
        if turn is not None and not self._ready_while_lent:
            return turn
        deadline = time.monotonic() + _LENT_SECONDS
        while turn is None:
            if time.monotonic() >= deadline:
                raise ValueError("the emulator service stayed busy")
            time.sleep(_TURN_RETRY_SECONDS)
            turn = self.try_turn()
        try:
            while not self.idle():
                if time.monotonic() >= deadline:
                    raise ValueError("the emulator service did not come back")
                time.sleep(_TURN_RETRY_SECONDS)
        except BaseException:
            os.close(turn)
            raise
        return turn

    def close(self) -> None:
        """Release the service lock; it is also released when the object is discarded."""
        self._hold.release()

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
            if not self.hold() or self._blocked():
                return False
            # A run may be taken while kisi works: it then waits in `stage` and is the next to start.
            self._ready_while_lent = self._lent()
            return self._ready_while_lent or self.idle()
        except (OSError, ValueError):
            return False

    def idle(self) -> bool:
        """Whether the service answers, runs this image's emulator, and has nothing to do."""
        try:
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
        if not self.hold():
            raise ValueError("another firmware worker holds the service lock")
        turn = self._take_turn()
        try:
            with self._staged(run_id) as folder:
                yield folder
        finally:
            os.close(turn)

    @contextmanager
    def _staged(self, run_id: str):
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

    def _accepted(self, run_id: str, params: dict, digest: str, state: _Exchange,
                  before_retry: Callable[[], object] = lambda: None) -> bytearray:
        request = {"schema": emulator_service.SCHEMA, "run": run_id, "emulator": emulator_service.EMULATOR,
                   "chip": emulator_service.CHIP, "params": params}
        deadline = time.monotonic() + _BUSY_SECONDS
        while True:
            self._mark()
            connection = self._connect(_CONNECT_SECONDS)
            buffer = bytearray()
            state.connection, state.sent = connection, True
            connection.sendall(emulator_service.encode(request))
            answer = emulator_service.decode(_first_line(connection, buffer))
            if set(answer) == {"accepted", "sha256"} and answer["accepted"] is True:
                if answer["sha256"] != digest:
                    raise ValueError("emulator binary differs")
                return buffer
            if answer == {"refused": "busy"} and time.monotonic() < deadline:
                before_retry()
                if _drain(connection, _CONNECT_SECONDS):
                    time.sleep(_BUSY_RETRY_SECONDS)
                    continue
            raise ValueError("emulator refused the run")

    def execute(self, run_id: str, stage: RunFolder, end_ns: int, pump: Callable[[], list[bytes]],
                *, realtime: bool = False, allowance: EmulatorAllowance | None = None) -> str:
        """Run one QEMU process in the service; return its binary's identity when the run is complete."""
        _check_parameters(run_id, end_ns, pump, _longest(allowance))
        if not isinstance(stage, _Staged):
            raise ValueError("invalid stage")  # noqa: TRY004 - public error contract
        try:
            digest = self.own_digest()
            self._mark()
        except OSError as error:
            raise ValueError("QEMU execution failed") from error
        params = {"end_ns": end_ns, **({"realtime": True} if realtime else {})}
        state = _Exchange()
        try:
            stage.publish()
            if allowance is None:
                buffer = self._accepted(run_id, params, digest, state)
                answer = _service_run(state.connection, stage, pump, buffer)
            else:
                attendance = _Attendance(stage, end_ns, allowance, "emulator:" + digest, realtime=realtime)
                attendance.course.tick()
                buffer = self._accepted(run_id, {**params, "allowance": True}, digest, state, attendance.course.tick)
                answer = _attended_run(state.connection, pump, buffer, attendance)
        except SystemExit:
            self._settle(state, _TERM_DRAIN_SECONDS)
            raise
        except OSError as error:
            self._settle(state, _DRAIN_SECONDS)
            raise ValueError("QEMU execution failed") from error
        except Ended:
            self._settle(state, _DRAIN_SECONDS)
            self._check_clean()
            raise
        except BaseException:
            self._settle(state, _DRAIN_SECONDS)
            raise
        self._settle(state, _DRAIN_SECONDS)
        if answer is STOP:
            self._check_clean()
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

    def _check_clean(self) -> None:
        """A run that was ended from here has ended only when its container says so."""
        if self._unconfirmed.exists():
            raise ValueError("QEMU cleanup not confirmed")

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
        except FileNotFoundError:
            return True  # A place without its volume holds nothing of any run.
        except OSError:
            return False


class Busy(ValueError):
    """The service had no time for kisi. The text is one sentence for people."""


class Stopped(ValueError):
    """The service left in the middle of kisi's calculation. The text is one sentence for people."""

    def __init__(self):
        super().__init__("The emulator service stopped during kisi's calculation")


class _UpToLineEnd:
    """A connection for `read_line` that leaves what follows the first line in the socket.

    kisi's two answer lines arrive together when this process gets no processor time during a short calculation.
    """

    def __init__(self, connection: socket.socket):
        self._connection = connection

    def settimeout(self, seconds: float) -> None:
        self._connection.settimeout(seconds)

    def recv(self, size: int) -> bytes:
        waiting = self._connection.recv(size, socket.MSG_PEEK)
        line_length = waiting.find(b"\n") + 1
        return self._connection.recv(line_length or len(waiting))


class KisiClient:
    """Sends one request at a time to kisi in the emulator service that serves it."""

    def __init__(self, place: Place, store_root: Path, interlock: Interlock | None = None):
        self._service = ServiceBackend(place, Path(emulator_service.BINARY), store_root)
        self._interlock = interlock or Interlock(store_root, exclusive=True)

    @classmethod
    def from_environment(cls, store_root: Path) -> "KisiClient":
        from tracecad.firmware.scheduler import takes_turns_with_impedance

        served = service_places()
        place = next(place for place in served if IMPEDANCE in place.serves)
        return cls(place, store_root, Interlock(store_root, takes_turns_with_impedance(served, machine_cores())))

    def run(self, mode: str, inputs: dict[str, bytes], patience_s: float) -> tuple[str, bytes]:
        """How the request ended and its results file. Raises ValueError with one sentence when it was refused.

        A service that stops in the middle is asked once more, if its turn comes again within the same patience.
        """
        deadline = time.monotonic() + patience_s
        try:
            return self._ask(self._turn(patience_s), mode, inputs)
        except Stopped as stopped:
            try:
                turn = self._turn(deadline - time.monotonic())
            except Busy:
                raise stopped from None
            return self._ask(turn, mode, inputs)

    def _ask(self, turns: tuple[int, int], mode: str, inputs: dict[str, bytes]) -> tuple[str, bytes]:
        """One request. It gives the turns back in every case."""
        try:
            run_id = uuid.uuid4().hex
            with self._service._staged(run_id) as folder:
                for name, data in inputs.items():
                    folder.create(name, data)
                folder.publish()
                ended = self._exchange(run_id, mode)
                return ended, _bounded(folder, kisi.RESULTS, kisi.Limits().results_bytes)
        except OSError as error:
            raise ValueError("The volume shared with the emulator service could not take kisi's files") from error
        finally:
            for turn in turns:
                os.close(turn)

    def _turn(self, patience_s: float) -> tuple[int, int]:
        """Take the service when it is idle, and the turn beside qualification runs."""
        deadline = time.monotonic() + patience_s
        while True:
            try:
                turns = self._try_turns()
            except OSError as error:
                raise ValueError("The store could not take the turn of kisi") from error
            if turns is not None:
                return turns
            if time.monotonic() >= deadline:
                raise Busy(f"The emulator service had no time for kisi within {patience_s:.0f} s; firmware runs go first")
            time.sleep(_BUSY_RETRY_SECONDS)

    def _try_turns(self) -> tuple[int, int] | None:
        """Both turns or none, also when something fails on the way."""
        # The service must answer before the turn is taken: a firmware worker counts a taken turn as a kisi that works.
        turn = self._service.try_turn() if self._service.idle() else None
        if turn is None:
            return None
        interlocked = None
        try:
            # Asked again under the lock: a run may have come and gone meanwhile.
            if not self._service._blocked() and self._service.idle():
                interlocked = self._interlock.enter(IMPEDANCE)
            return None if interlocked is None else (turn, interlocked)
        finally:
            if interlocked is None:
                os.close(turn)

    def _exchange(self, run_id: str, mode: str) -> str:
        try:
            connection = self._service._connect(_CONNECT_SECONDS)
        except OSError as error:
            raise Stopped from error
        try:
            connection.sendall(emulator_service.encode(
                {"schema": emulator_service.SCHEMA, "run": run_id, "kisi": kisi.SHA256, "mode": mode}))
            answer = emulator_service.decode(emulator_service.read_line(_UpToLineEnd(connection), _CONNECT_SECONDS))
            if answer != {"accepted": True, "sha256": kisi.SHA256}:
                raise ValueError(_REFUSALS.get(answer.get("refused"), "The emulator service refused kisi's request"))
            answer = emulator_service.decode(emulator_service.read_line(connection, _KISI_SECONDS))
            if set(answer) != {"exit", "ended"} or type(answer["ended"]) is not str:
                raise ValueError("The emulator service gave an invalid answer for kisi")
            return answer["ended"]
        except TimeoutError as error:
            raise ValueError("The emulator service did not answer kisi's request in time") from error
        except (OSError, emulator_service.ProtocolError) as error:
            raise Stopped from error
        finally:
            if not _drain(connection, _DRAIN_SECONDS):
                # kisi may still run in there; the next firmware run waits for the service's longest life.
                try:
                    self._service._mark()
                finally:
                    connection.close()


_REFUSALS = {
    "unavailable": "kisi is not installed in the emulator service; update its image",
    "version": f"The emulator service has another version of kisi than {kisi.VERSION}; run both services from one image",
    "busy": "The emulator service is busy",
    "invalid": "The emulator service does not accept kisi's request; run both services from one image",
}


def _bounded(folder: RunFolder, name: str, limit: int) -> bytes:
    """A regular file of the folder, up to a limit. Empty when it is missing."""
    try:
        with folder.open(name) as source:
            data = source.read(limit + 1)
    except FileNotFoundError:
        return b""
    if len(data) > limit:
        raise ValueError("kisi's results are too long")
    return data
