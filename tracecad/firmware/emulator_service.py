"""The firmware emulator service: one patched QEMU run at a time over the trace.emulator/1 socket protocol.

A run of a user, which carries an allowance, has no limits of its own here: the worker decides how long it works and when it
pauses, and must show every few moments that it is still there. Runs without one are evidence and keep their fixed limits.

It also takes one other, bounded kind of request between firmware runs: kisi, over files staged like a run's.

It runs as PID 1 of the `emulator` container and exits after each run, so that the restart policy gives every run a
fresh container. Importing it needs only the standard library; the QEMU helpers load on the run path.
"""

import argparse
import ctypes
import hashlib
import json
import os
import re
import resource
import select
import selectors
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import NoReturn

from tracecad.firmware import confine, emulator_health, kisi, seats
from tracecad.firmware.protocol import MAX_LINE, SCHEMA, ProtocolError, decode, encode

SOCKET = "control.sock"
VOLUME = "/run/trace-emulator"
BINARY = "/opt/qemu/bin/qemu-system-xtensa"
MAX_STDERR = 1024 * 1024
MAX_OUTPUT = 16 * 1024 * 1024
ANSWER_SECONDS = 5
PING_SECONDS = 2
# How long an emulator with a seat waits for the worker to fill in the files of a run.
GO_SECONDS = 30
RUN_SECONDS = 130
IDLE_SECONDS = 120
STOP_SECONDS = 10
# Docker doubles its restart delay for containers that lived less than 10 s.
MIN_LIFE_SECONDS = 11
MAX_PENDING = 8
MAX_NAMED_PROCESSES = 8
# The longest a run's connection can stay open after acceptance; a worker waits this long before it trusts the service again.
LONGEST_LIFE_SECONDS = RUN_SECONDS + STOP_SECONDS + 10
# A user's run ends when its worker says nothing for this long.
SILENCE_SECONDS = 60
# It stands still while its volume has less room than the first, and goes on from the second.
HOLD_BELOW_BYTES, GO_ON_FROM_BYTES = 16 * 1024 * 1024, 32 * 1024 * 1024
PAUSE, CONTINUE, ALIVE = b"P\n", b"C\n", b"K\n"
# The answer to each PAUSE, once the kernel has said that no thread of the emulator works any more.
STANDS_STILL = b"S\n"
OLD_IMAGE, OLD_IMAGE_WORD = "old-image", b"lab-clock"
OLD_IMAGE_WORDS = (OLD_IMAGE_WORD, b"lab-live-analog")
# Directory levels the iterative removal holds open at once; the volume's inode limit (64) is far below it.
MAX_REMOVAL_DEPTH = 256
END_NS_LIMIT = 60_000_000_000
# The chip time of a user's run: the largest integer that JSON and a browser keep exactly, about 104 days.
LONGEST_NS = 2**53 - 1
_RUN = re.compile(r"[0-9a-f]{32}", re.ASCII)
_REQUEST_KEYS = {"schema", "run", "emulator", "chip", "params"}
_KISI_KEYS = {"schema", "run", "kisi", "mode"}
_FLAGS = {"realtime", "allowance"}
_PING_KEYS = {"schema", "ping"}
_HEALTH_KEYS = {"schema", "health"}
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_PR_SET_PDEATHSIG = 1
_PR_SET_DUMPABLE = 4
_PR_GET_DUMPABLE = 3
_LINUX = sys.platform == "linux"
_TERMINATION = (signal.SIGTERM, signal.SIGINT)
_O_PATH = getattr(os, "O_PATH", os.O_RDONLY)
EMULATOR, CHIP = "qemu-esp32", "esp32"


@dataclass(frozen=True)
class Part:
    """What one (emulator, chip) pair accepts: its parameters and whether it takes control lines."""

    params: tuple[str, ...]
    control: bool
    profile: str = EMULATOR


C6, C6_CHIP = "qemu-esp32c6", "esp32c6"
RENODE_STM32F4, RENODE_STM32F4_CHIP = "renode-stm32f4", "stm32f4"
RENODE_ROOT = Path("/opt/renode")
RENODE_FSIZE = 64 * 1024 * 1024
C6_BINARY = "qemu-system-riscv32"
C6_ROM = "esp32c6_rev0_rom.elf"
C6_ROM_SHA256 = "788e1d38724aeb8fd974fa10c4a7b089c02627d35342ce84b9e0b12b239f3551"
PARTS = {
    (EMULATOR, CHIP): Part(params=("end_ns",), control=True),
    (C6, C6_CHIP): Part(params=("end_ns", "sha256"), control=False, profile=C6),
    (RENODE_STM32F4, RENODE_STM32F4_CHIP): Part(params=("end_ns", "sha256"), control=False, profile=RENODE_STM32F4),
}


def machine(profile: str) -> str:
    for emulator, chip in PARTS:
        if profile == emulator:
            return chip
    raise ValueError("unsupported emulator profile")


class Refused(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Request:
    run: str
    end_ns: int
    part: Part
    realtime: bool = False
    allowance: bool = False
    peer: dict | None = None


@dataclass(frozen=True)
class KisiRequest:
    run: str
    mode: str
    program: Path


def _execution():
    """The QEMU helpers, loaded only when a run needs them."""
    from tracecad.firmware import execution

    return execution


def receive(connection: socket.socket, deadline: float) -> bytes:
    """One chunk, waiting no longer than `deadline`, so that a slow sender cannot extend the limit."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("no complete line in time")
    connection.settimeout(remaining)
    return connection.recv(MAX_LINE)


def read_line(connection: socket.socket, seconds: float) -> bytes:
    """Read exactly one line within `seconds`."""
    deadline = time.monotonic() + seconds
    data = bytearray()
    while True:
        chunk = receive(connection, deadline)
        if not chunk:
            raise ProtocolError("connection closed")
        data += chunk
        end = data.find(b"\n")
        if end >= 0:
            if end != len(data) - 1:
                raise ProtocolError("data after line")
            return bytes(data)
        if len(data) > MAX_LINE:
            raise ProtocolError("line too long")


def _blocking(connection: socket.socket) -> None:
    connection.setblocking(True)
    connection.settimeout(ANSWER_SECONDS)


def _send(connection: socket.socket, message: dict) -> None:
    _blocking(connection)
    try:
        connection.sendall(encode(message))
    except OSError:
        pass


def _is_ping(message: dict) -> bool:
    return set(message) == _PING_KEYS and message["schema"] == SCHEMA and message["ping"] is True


def _request(message: dict) -> Request:
    if set(message) != _REQUEST_KEYS or message["schema"] != SCHEMA:
        raise ProtocolError("invalid request")
    run, emulator, chip, params = message["run"], message["emulator"], message["chip"], message["params"]
    if type(run) is not str or not _RUN.fullmatch(run) or type(emulator) is not str or type(chip) is not str:
        raise ProtocolError("invalid request")
    if (emulator, chip) not in PARTS:
        raise Refused("unsupported")
    part = PARTS[(emulator, chip)]
    if (type(params) is not dict or not set(part.params) <= set(params)
            or set(params) - set(part.params) - _FLAGS - {"peer"}
            or any(type(params.get(flag, False)) is not bool for flag in _FLAGS)):
        raise ProtocolError("invalid parameters")
    end_ns = params["end_ns"]
    allowance = params.get("allowance", False)
    peer = params.get("peer")
    if emulator in (C6, RENODE_STM32F4) and ("peer" in params or params.get("realtime") or type(params["sha256"]) is not str
                           or not re.fullmatch("[0-9a-f]{64}", params["sha256"])):
        raise ProtocolError("invalid C6 parameters")
    if "peer" in params:
        from tracecad.firmware.network_link import make_peer

        try:
            make_peer(peer)
        except ValueError:
            raise ProtocolError("invalid peer") from None
        if allowance or params.get("realtime", False):
            raise ProtocolError("invalid peer mode")
    if type(end_ns) is not int or not 1 <= end_ns <= (LONGEST_NS if allowance else END_NS_LIMIT):
        raise ProtocolError("invalid end_ns")
    return Request(run=run, end_ns=end_ns, part=part, realtime=params.get("realtime", False), allowance=allowance, peer=peer)


def _kisi_request(message: dict) -> KisiRequest:
    """A request for kisi. The worker names the program it expects, so that two image versions never mix."""
    run, mode, expected = message["run"], message["mode"], message["kisi"]
    if (message["schema"] != SCHEMA or type(run) is not str or not _RUN.fullmatch(run)
            or type(mode) is not str or mode not in kisi.MODES or type(expected) is not str):
        raise ProtocolError("invalid request")
    program = kisi.program()
    found = kisi.digest(program)
    if found is None:
        raise Refused("unavailable")
    if found != kisi.SHA256 or found != expected:
        raise Refused("version")
    return KisiRequest(run=run, mode=mode, program=program)


def digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def c6_files(binary: Path) -> tuple[Path, Path]:
    """Fixed paths relative to the trusted installation, never supplied by a request."""
    return binary.with_name(C6_BINARY), binary.parent.parent / "share/qemu" / C6_ROM


@lru_cache(maxsize=16)
def _artifact_digest(path: Path, _stamp: tuple[int, ...]) -> str:
    """Avoid hashing the same read-only executable during every health check."""
    return digest_file(path)


def _installed_digest(path: Path) -> str:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("invalid C6 installation")
    return _artifact_digest(path, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


def c6_digest(binary: Path) -> str:
    """Bind the service identity to both the image's recorded executable and Espressif's ROM."""
    program, rom = c6_files(binary)
    manifest = program.with_suffix(".sha256")
    info = manifest.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != 65 or not os.access(program, os.X_OK):
        raise ValueError("invalid C6 installation")
    executable = _installed_digest(program)
    if manifest.read_bytes() != (executable + "\n").encode() or _installed_digest(rom) != C6_ROM_SHA256:
        raise ValueError("C6 installation differs")
    return hashlib.sha256(f"{C6}:{executable}:{C6_ROM_SHA256}".encode()).hexdigest()


def renode_files(renode_root: Path = RENODE_ROOT) -> tuple[Path, Path, Path, Path, Path]:
    tools = Path(__file__).resolve().parents[2] / "tools" / "renode"
    return (renode_root / "renode", renode_root / "renode-runtime.json",
            renode_root / "librenode_noexec.so", tools / "stm32f411ceu6.repl", tools / "stm32_lab_tap.py")


@lru_cache(maxsize=4)
def _bundle_digest_cached(root: Path, entries: tuple[tuple[str, tuple[int, ...]], ...]) -> tuple[int, str]:
    data = "".join(f"{name} {_artifact_digest(root / name, stamp)}\n" for name, stamp in entries)
    return len(entries), hashlib.sha256(data.encode()).hexdigest()


def bundle_digest(renode_root: Path) -> tuple[int, str]:
    root = Path(renode_root)
    bundle = root / "bundle"
    if not stat.S_ISDIR(bundle.lstat().st_mode):
        raise ValueError("invalid Renode bundle")
    entries = []
    pending = [bundle]
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as children:
            for child in children:
                info = child.stat(follow_symlinks=False)
                path = Path(child.path)
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                elif stat.S_ISREG(info.st_mode):
                    stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                    entries.append((path.relative_to(root).as_posix(), stamp))
                else:
                    raise ValueError("invalid Renode bundle")
    return _bundle_digest_cached(root, tuple(sorted(entries)))


def renode_digest(renode_root: Path = RENODE_ROOT) -> str:
    binary, manifest, shim, repl, tap = renode_files(renode_root)
    info = manifest.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
        raise ValueError("invalid Renode installation")
    try:
        contents = json.loads(manifest.read_bytes())
    except (ValueError, UnicodeDecodeError) as error:
        raise ValueError("invalid Renode installation") from error
    hashes = ("renode", "librenode_noexec.so", "tlib/Antmicro.Renode.translate-arm-m-le.so", "bundle_sha256")
    if (not isinstance(contents, dict) or set(contents) != {*hashes, "bundle_files"}
            or type(contents["bundle_files"]) is not int or contents["bundle_files"] < 1
            or any(not isinstance(contents[key], str) or not re.fullmatch(r"[0-9a-f]{64}", contents[key])
                   for key in hashes)):
        raise ValueError("invalid Renode installation")
    if (not os.access(binary, os.X_OK) or _installed_digest(binary) != contents["renode"]
            or _installed_digest(shim) != contents["librenode_noexec.so"]
            or _installed_digest(renode_root / hashes[2]) != contents[hashes[2]]
            or bundle_digest(renode_root) != (contents["bundle_files"], contents["bundle_sha256"])):
        raise ValueError("invalid Renode installation")
    identity = (f"{RENODE_STM32F4}:{contents['renode']}:{contents['bundle_sha256']}:"
                f"{contents[hashes[1]]}:{contents[hashes[2]]}:{_installed_digest(repl)}:{_installed_digest(tap)}")
    return hashlib.sha256(identity.encode()).hexdigest()


def _prctl(option: int, value: int = 0) -> int | None:
    if not _LINUX:
        return None
    try:
        return ctypes.CDLL(None, use_errno=True).prctl(option, value, 0, 0, 0)
    except (OSError, AttributeError):
        return None


def _harden() -> bool:
    """Make this process undumpable, so that its own uid cannot attach to it; as PID 1 the result is checked."""
    _prctl(_PR_SET_DUMPABLE, 0)
    if os.getpid() == 1 and _LINUX:
        return _prctl(_PR_GET_DUMPABLE, 0) == 0
    return True


def _child_limits() -> None:
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT, MAX_OUTPUT))
    _prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)


def _renode_child_limits() -> None:
    largest = _largest_file()
    limit = RENODE_FSIZE if largest == resource.RLIM_INFINITY else min(RENODE_FSIZE, largest)
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
    _prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)


def _largest_file() -> int:
    """What the container lets a file grow to. An older docker-compose.yml sets a limit."""
    return resource.getrlimit(resource.RLIMIT_FSIZE)[1]


def _user_child_limits() -> None:
    resource.setrlimit(resource.RLIMIT_FSIZE, (_largest_file(), _largest_file()))
    _prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)
    with suppress(OSError):
        # When the container runs out of memory the kernel ends the run and not this service, which says so.
        Path("/proc/self/oom_score_adj").write_text("1000")


class _Folder:
    """A run folder, reached only by descriptor and by names relative to it."""

    def __init__(self, descriptor: int):
        self.descriptor = descriptor

    def stat(self, name: str):
        try:
            return os.stat(name, dir_fd=self.descriptor, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def regular(self, name: str) -> bool:
        info = self.stat(name)
        return info is not None and stat.S_ISREG(info.st_mode)

    def read(self, name: str, limit: int) -> bytes:
        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=self.descriptor), "rb") as source:
            data = source.read(limit + 1)
        if len(data) > limit:
            raise ValueError("input too long")
        return data

    def create(self, name: str):
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        return os.fdopen(os.open(name, flags, 0o600, dir_fd=self.descriptor), "wb")

    def close(self) -> None:
        os.close(self.descriptor)


class _SeatFolder(_Folder):
    """A run folder whose files were all made before the run. An output is there once it was opened."""

    def __init__(self, root: int, name: str):
        os.mkdir(name, 0o700, dir_fd=root)
        super().__init__(os.open(name, _DIRECTORY, dir_fd=root))
        self._root, self._name = root, name

    def regular(self, name: str) -> bool:
        info = self.stat(name)
        return info is not None and seats.was_opened(info)

    def create(self, name: str):
        return os.fdopen(os.open(name, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=self.descriptor), "wb")

    def close(self) -> None:
        """The worker reads on: it has the files open."""
        super().close()
        remove_entry(self._root, self._name)


def _open_run(volume: Path, run: str, inputs: tuple[str, ...], outputs: tuple[str, ...]) -> _Folder:
    root = open_private_directory(volume)
    try:
        descriptor = os.open(run, _DIRECTORY, dir_fd=root)
    except OSError:
        raise ProtocolError("missing run") from None
    finally:
        os.close(root)
    folder = _Folder(descriptor)
    try:
        if not all(folder.regular(name) for name in inputs):
            raise ProtocolError("missing input")
        if any(folder.stat(name) is not None for name in outputs):
            raise ProtocolError("output exists")
    except BaseException:
        folder.close()
        raise
    return folder


def open_private_directory(path, parent: int | None = None) -> int:
    """Open a directory this process owns, refusing links. Its mode is set to 0700 first: a leftover may have closed it."""
    first = os.open(path, _O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
    try:
        if _LINUX:
            os.chmod(f"/proc/self/fd/{first}", 0o700)
            return os.open(f"/proc/self/fd/{first}", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        return os.open(path, _DIRECTORY, dir_fd=parent)
    finally:
        os.close(first)


def _unlink(parent: int, name: str) -> bool:
    try:
        os.unlink(name, dir_fd=parent)
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


def _rmdir(parent: int, name: str) -> bool:
    try:
        os.rmdir(name, dir_fd=parent)
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


def _frame(parent: int, name: str) -> list:
    """One directory level of the removal: its descriptor, the names still to visit, and where it sits."""
    descriptor = open_private_directory(name, parent)
    try:
        names = os.listdir(descriptor)
    except OSError:
        os.close(descriptor)
        raise
    return [descriptor, names, name, parent]


def _remove_tree(parent: int, name: str) -> bool:
    """Remove an entry of an open directory without following links; iterative, one descriptor per level.

    An entry that cannot be opened or removed, or that is deeper than MAX_REMOVAL_DEPTH, is left in place and reported;
    the rest is still removed. Returns whether everything went.
    """
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        return _unlink(parent, name)
    try:
        frames = [_frame(parent, name)]
    except FileNotFoundError:
        return True
    except OSError:
        return False
    complete = True
    try:
        while frames:
            descriptor, names, current, owner = frames[-1]
            if not names:
                frames.pop()
                os.close(descriptor)
                complete &= _rmdir(owner, current)
                continue
            entry = names.pop()
            try:
                info = os.stat(entry, dir_fd=descriptor, follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError:
                complete = False
                continue
            if not stat.S_ISDIR(info.st_mode):
                complete &= _unlink(descriptor, entry)
            elif len(frames) >= MAX_REMOVAL_DEPTH:
                complete = False
            else:
                try:
                    frames.append(_frame(descriptor, entry))
                except FileNotFoundError:
                    pass
                except OSError:
                    complete = False
    finally:
        for frame in frames:
            os.close(frame[0])
    return complete


def remove_entry(root: int, name: str) -> bool:
    """Remove one entry of an open directory, never following it. An entry already gone counts as removed."""
    return _remove_tree(root, name)


def _is_socket(root: int, name: str) -> bool:
    try:
        return stat.S_ISSOCK(os.stat(name, dir_fd=root, follow_symlinks=False).st_mode)
    except FileNotFoundError:
        return False


def clear_entries(root: int, keep_sockets: bool = False, older_than: float | None = None) -> bool:
    """Remove every entry of an open directory, and only the older ones when `older_than` is given.

    A live socket named as the service's socket is kept when `keep_sockets`. Returns whether everything went.
    """
    complete = True
    for name in os.listdir(root):
        if keep_sockets and name == SOCKET and _is_socket(root, name):
            continue
        if older_than is not None:
            try:
                stamp = os.stat(name, dir_fd=root, follow_symlinks=False).st_mtime
            except FileNotFoundError:
                continue
            if stamp > older_than:
                continue
        complete &= remove_entry(root, name)
    return complete


def _clear(volume: Path, keep_sockets: bool = False, older_than: float | None = None) -> bool:
    root = open_private_directory(volume)
    try:
        return clear_entries(root, keep_sockets, older_than)
    finally:
        os.close(root)


def _oversized(folder: _Folder, stderr, limit: int = MAX_OUTPUT) -> bool:
    if os.fstat(stderr.fileno()).st_size > MAX_STDERR:
        return True
    for name in _execution().OUTPUTS:
        info = folder.stat(name)
        if info is not None and stat.S_ISREG(info.st_mode) and info.st_size > limit:
            return True
    return False


class _UserRun:
    """QEMU of a user's run and what its worker says about it."""

    def __init__(self, process: subprocess.Popen, volume: Path, profile: str = EMULATOR):
        self._profile = profile
        self.outgoing = bytearray()
        self._process, self._volume = process, volume
        self._incoming = bytearray()
        self._heard = time.monotonic()
        self._paused = self._held = self._stands = False
        self._has_stopped = False  # As far as the kernel has said since the last signal.
        self._unanswered_pauses = 0

    def listen(self, connection: socket.socket) -> str | None:
        """Take the lines that have come. Says how that ends the run, if it does: "closed", "invalid" or "silence"."""
        try:
            chunk = connection.recv(MAX_LINE)
        except BlockingIOError:
            chunk = None
        except OSError:
            return "closed"
        if chunk == b"":
            return "closed"
        self._incoming += chunk or b""
        while (end := self._incoming.find(b"\n")) >= 0:
            if not self._obey(bytes(self._incoming[:end + 1])):
                return "invalid"
            del self._incoming[:end + 1]
            self._heard = time.monotonic()
        if max(len(self._incoming), len(self.outgoing)) > MAX_LINE:
            return "invalid"
        return "silence" if time.monotonic() - self._heard >= SILENCE_SECONDS else None

    def _obey(self, line: bytes) -> bool:
        """Whether the line is one that a worker may send."""
        if line in (PAUSE, CONTINUE):
            self._paused = line == PAUSE
            self._unanswered_pauses += self._paused
        elif _execution().valid_command(line, profile=self._profile):
            self.outgoing.extend(line)
        elif line != ALIVE:
            return False
        return True

    def stand_or_go(self) -> None:
        """Stop or continue QEMU. A pause for others and a hold for room are two reasons; it works without both only."""
        room = os.statvfs(self._volume)
        free = room.f_bavail * room.f_frsize
        self._held = free < (GO_ON_FROM_BYTES if self._held else HOLD_BELOW_BYTES)
        stands = self._paused or self._held
        if stands != self._stands:
            self._process.send_signal(signal.SIGSTOP if stands else signal.SIGCONT)
            self._stands = stands
            self._has_stopped = False

    def confirm(self, connection: socket.socket) -> None:
        """Answer the pauses once QEMU stands still for them. The signal alone proves nothing: a thread may still work."""
        if not self._unanswered_pauses:
            return
        self._has_stopped = self._has_stopped or _is_stopped(self._process)
        with suppress(OSError):  # No room now: again at the next look. A closed connection is seen by `listen`.
            while self._has_stopped and self._unanswered_pauses:
                connection.send(STANDS_STILL)
                self._unanswered_pauses -= 1


def _is_stopped(process: subprocess.Popen) -> bool:
    """Whether the kernel reports a child as stopped, which it does when the last of its threads has stopped."""
    if process.returncode is not None:
        return False
    pid, status = os.waitpid(process.pid, os.WNOHANG | os.WUNTRACED)
    if pid == 0:
        return False
    if os.WIFSTOPPED(status):
        return True
    process.returncode = os.waitstatus_to_exitcode(status)
    return False


class Service:
    def __init__(self, volume: Path, binary: Path, run_seconds: float = RUN_SECONDS, renode_root: Path = RENODE_ROOT):
        self.volume = Path(volume)
        self.binary = Path(binary)
        self.renode_root = Path(renode_root)
        self.run_seconds = run_seconds
        try:
            self.digest = digest_file(self.binary)
        except OSError as missing:
            self.digest = None
            try:
                c6_digest(self.binary)
            except (OSError, ValueError):
                try:
                    renode_digest(self.renode_root)
                except (OSError, ValueError):
                    raise missing from None
        self.listener = None
        self.busy = False

    def open(self) -> None:
        """Publish the socket. Other entries stay, because the worker may still be reading the last run's outputs.

        The worker clears the volume before each run. Only when leftovers prevent the start does the service do it.
        """
        try:
            self.listener = self._publish()
        except OSError:
            _clear(self.volume)
            self.listener = self._publish()

    def _publish(self) -> socket.socket:
        """Bind under a temporary name, then rename it into place; its mode is 0600."""
        temporary = f"{SOCKET}.{os.getpid()}.tmp"
        root = open_private_directory(self.volume)
        try:
            for name in (temporary, SOCKET):
                remove_entry(root, name)
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                previous = os.umask(0o177)
                try:
                    listener.bind(str(self.volume / temporary))
                finally:
                    os.umask(previous)
                listener.listen(MAX_PENDING)
                os.rename(temporary, SOCKET, src_dir_fd=root, dst_dir_fd=root)
            except BaseException:
                listener.close()
                raise
        finally:
            os.close(root)
        return listener

    def serve(self) -> None:
        """Serve connections until one run has been done."""
        while True:
            ready, _, _ = select.select([self.listener], [], [], IDLE_SECONDS)
            if not ready:
                _clear(self.volume, keep_sockets=True, older_than=time.time() - IDLE_SECONDS)
                continue
            if self._serve_one():
                return

    def _serve_one(self) -> bool:
        """Take the connection that waits. Returns whether it was a run."""
        try:
            connection, _ = self.listener.accept()
        except ConnectionAbortedError:  # Of macOS, for a caller who has gone.
            return False
        with connection:
            try:
                return self._handle(connection)
            except BaseException:
                # The connection closes on the way out; by then nothing else may be left.
                _end_everything()
                raise

    def close(self) -> None:
        self.listener.close()

    def _run_folder(self, _connection: socket.socket, run: str, inputs: tuple[str, ...], outputs: tuple[str, ...]) -> _Folder:
        """The folder of a run that was asked for, with its inputs. The worker has staged it on the volume."""
        return _open_run(self.volume, run, inputs, outputs)

    def _prepare_child(self, has_allowance: bool, profile: str = EMULATOR) -> Callable[[], None]:
        """What a child does before it becomes QEMU or kisi."""
        if has_allowance:
            if profile == RENODE_STM32F4:
                def prepare_renode_user() -> None:
                    _renode_child_limits()
                    with suppress(OSError):
                        Path("/proc/self/oom_score_adj").write_text("1000")
                return prepare_renode_user
            return _user_child_limits
        return _renode_child_limits if profile == RENODE_STM32F4 else _child_limits

    def _answer_about_itself(self, message: dict) -> dict | None:
        """The answer to a question that is no run, which it answers at any time."""
        return self.ready_answer() if _is_ping(message) else None

    def _handle(self, connection: socket.socket) -> bool:
        _blocking(connection)
        try:
            message = decode(read_line(connection, ANSWER_SECONDS))
        except (ProtocolError, OSError):
            _send(connection, {"refused": "invalid"})
            return False
        if (answer := self._answer_about_itself(message)) is not None:
            _send(connection, answer)
            return False
        if set(message) == _KISI_KEYS:
            return self._handle_kisi(connection, message)
        try:
            request = _request(message)
            digest = self._identity(request.part.profile)
            if request.part.profile in (C6, RENODE_STM32F4) and message["params"]["sha256"] != digest:
                raise Refused("version")
            folder = self._run_folder(connection, request.run, _execution().INPUTS, _execution().OUTPUTS)
        except Refused as refusal:
            _send(connection, {"refused": refusal.reason})
            return False
        except ProtocolError:
            _send(connection, {"refused": "invalid"})
            return False
        try:
            # A seat may wait up to GO_SECONDS for the worker to finish staging.
            if request.part.profile in (C6, RENODE_STM32F4) and self._identity(request.part.profile) != digest:
                raise Refused("version")
            process, stderr = self._start(request)
        except Refused as refusal:
            folder.close()
            _send(connection, {"refused": refusal.reason})
            return False
        try:
            _send(connection, {"accepted": True, "sha256": digest})
            drive = self._drive_user if request.allowance else self._drive
            drive(connection, request, folder, process, stderr)
        finally:
            if request.peer is not None:
                process.peer_socket.close()
            folder.close()
            stderr.close()
        return True

    def _supports_renode(self) -> bool:
        return False

    def _identity(self, profile: str) -> str:
        if profile == EMULATOR and self.digest is not None:
            return self.digest
        if profile == C6:
            with suppress(OSError, ValueError):
                return c6_digest(self.binary)
        if profile == RENODE_STM32F4 and self._supports_renode():
            with suppress(OSError, ValueError):
                return renode_digest(self.renode_root)
        raise Refused("unavailable")

    def ready_answer(self) -> dict:
        """What the service runs. While kisi runs it adds `busy`, so that no firmware run is sent to it."""
        supports = []
        for emulator, chip in PARTS:
            with suppress(Refused):
                supports.append({"emulator": emulator, "chip": chip, "sha256": self._identity(emulator)})
        answer = {"ready": True, "supports": supports}
        return {**answer, "busy": "kisi"} if self.busy else answer

    def _handle_kisi(self, connection: socket.socket, message: dict) -> bool:
        """Run kisi over a staged folder, with the same end as a firmware run: nothing is left, then the answer."""
        try:
            request = _kisi_request(message)
            folder = self._run_folder(connection, request.run, kisi.INPUTS, (kisi.RESULTS,))
        except Refused as refusal:
            _send(connection, {"refused": refusal.reason})
            return False
        except ProtocolError:
            _send(connection, {"refused": "invalid"})
            return False
        try:
            try:
                commands = kisi.plan(request.mode, kisi.read_names(folder.read(kisi.NAMES, kisi.MAX_NAMES_BYTES)))
                results = folder.create(kisi.RESULTS)
            except (OSError, ValueError):
                _send(connection, {"refused": "invalid"})
                return False
            _send(connection, {"accepted": True, "sha256": kisi.SHA256})
            with results:
                ended = self._drive_kisi(connection, kisi.Run(self.volume / request.run, request.program, results), commands)
            if ended != "stopped":
                _send(connection, {"exit": 0 if ended == "complete" else None, "ended": ended})
        finally:
            folder.close()
        return True

    def _drive_kisi(self, connection: socket.socket, run: kisi.Run, commands: list[kisi.Command]) -> str:
        """Run the commands until done or the worker leaves, answering other connections meanwhile."""
        selector = selectors.DefaultSelector()
        pending: dict[socket.socket, tuple[bytearray, float]] = {}
        connection.setblocking(False)
        self.listener.setblocking(False)
        self.busy = True
        selector.register(self.listener, selectors.EVENT_READ, "listener")
        selector.register(connection, selectors.EVENT_READ, "worker")

        def wait(seconds: float) -> bool:
            for key, _ in selector.select(timeout=seconds):
                if key.data == "worker":
                    return False  # There is nothing to say during a run, so the worker has closed or broken the rules.
                if key.data == "listener":
                    self._accept(selector, pending)
                else:
                    self._pending(selector, pending, key.fileobj)
            self._expire(selector, pending)
            return True

        try:
            return run.all(commands, wait, self._prepare_child(has_allowance=False))
        except subprocess.SubprocessError:
            return "unavailable"  # The child could not be prepared, so kisi has not started.
        except OSError:
            return "exited"
        finally:
            _end_everything(run.child)
            selector.close()
            for other in pending:
                other.close()

    def _start(self, request: Request):
        execution, root = _execution(), str(self.volume / request.run)
        profile = request.part.profile
        binary = self.binary
        clock = f"{root}/{execution.CLOCK}"
        if profile == RENODE_STM32F4:
            if not self._supports_renode():
                raise Refused("unavailable")
            if request.realtime or request.peer is not None:
                raise Refused("invalid")
            binary, _, shim, repl, tap = renode_files(self.renode_root)
            qemu = ["--disable-xwt", "--console", "-e", f"include @{tap}"]
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/tmp", "TMPDIR": "/tmp",
                "DOTNET_BUNDLE_EXTRACT_BASE_DIR": str(self.renode_root / "bundle"),
                "DOTNET_EnableDiagnostics": "0", "DOTNET_EnableWriteXorExecute": "0",
                "DOTNET_GCHeapHardLimit": "0x10000000", "LD_PRELOAD": str(shim),
                "TRACE_RUN_ROOT": root, "TRACE_END_NS": str(request.end_ns),
                "TRACE_CLOCK_PATH": clock, "TRACE_REPL_PATH": str(repl),
            }
        elif request.allowance:
            qemu = execution.user_arguments(root, request.end_ns, realtime=request.realtime, clock=clock, profile=profile)
        else:
            sleeps = request.realtime or request.peer is not None  # With a clock its idle waits would be cut into short steps.
            qemu = execution.qemu_arguments(root, request.end_ns, realtime=sleeps,
                                            clock=None if sleeps else clock, profile=profile)
        if profile != RENODE_STM32F4:
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        if profile == C6:
            binary, rom = c6_files(self.binary)
            qemu.extend(["-bios", str(rom)])
        parent, child = (None, None)
        stderr = tempfile.TemporaryFile()  # noqa: SIM115 - closed by the caller
        try:
            if request.peer is not None:
                parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
                index = qemu.index("-nic")
                qemu[index:index + 2] = [
                    "-nic", f"socket,model=esp32_wifi,fd={child.fileno()}",
                    "-global", "esp32_wifi.ssid=trace-netsim", "-global", "esp32_wifi.channel=1",
                ]
            process = subprocess.Popen(
                [str(binary), *qemu], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=stderr,
                env=env,
                preexec_fn=self._prepare_child(request.allowance, profile),  # noqa: PLW1509 - the service runs one thread
                **({"pass_fds": (child.fileno(),)} if child is not None else {}),
            )
        except BaseException as error:
            stderr.close()
            if parent is not None:
                parent.close()
            if isinstance(error, (OSError, subprocess.SubprocessError)):
                raise Refused("unavailable") from None
            raise
        finally:
            if child is not None:
                child.close()
        if parent is not None:
            process.peer_socket = parent
        return process, stderr

    def _drive(self, connection, request, folder, process, stderr) -> None:
        """Pass control lines to QEMU until it exits or the run ends for another reason, then stop the container and answer.

        The answer comes only after stop_container_processes has confirmed that nothing else is left; the outputs are
        looked at only after that too.
        """
        execution = _execution()
        link = None
        if request.peer is not None:
            from tracecad.firmware.network_link import Link, make_peer

            link = Link(process.peer_socket, make_peer(request.peer))
        selector = selectors.DefaultSelector()
        pending: dict[socket.socket, tuple[bytearray, float]] = {}
        buffer, outgoing = bytearray(), bytearray()
        deadline = time.monotonic() + self.run_seconds
        connection.setblocking(False)
        self.listener.setblocking(False)
        os.set_blocking(process.stdin.fileno(), False)
        selector.register(self.listener, selectors.EVENT_READ, "listener")
        if link is not None:
            selector.register(link.connection, selectors.EVENT_READ, "peer")
        ended, status = None, "ok"
        try:
            while process.poll() is None:
                if time.monotonic() >= deadline:
                    ended = "timeout"
                    break
                if _oversized(folder, stderr):
                    ended = "output-limit"
                    break
                peer_ready = link is not None and not link.closed and link.has_frame
                for key, _ in selector.select(timeout=0 if peer_ready else 0.05):
                    if key.data == "listener":
                        self._accept(selector, pending)
                    elif key.data == "peer":
                        peer_ready = True
                    else:
                        self._pending(selector, pending, key.fileobj)
                status = self._commands(connection, buffer, outgoing, request)
                if status != "ok":
                    break
                self._expire(selector, pending)
                self._flush(process, outgoing)
                if peer_ready:
                    try:
                        link.service(folder)
                        if link.closed:
                            selector.unregister(link.connection)
                        else:
                            events = selectors.EVENT_READ | (selectors.EVENT_WRITE if link.outgoing else 0)
                            selector.modify(link.connection, events, "peer")
                    except (OSError, ValueError):
                        ended = "network-error"
                        break
            natural = ended is None and status == "ok"
        finally:
            self._end_run(process, selector, pending)
        if natural:
            ended = self._finished(process, folder, stderr, request, execution)
        if status == "closed":
            return
        if status == "invalid":
            _send(connection, {"refused": "invalid"})
            return
        code = process.returncode if process.returncode is not None and process.returncode >= 0 else None
        answer = {"exit": code, "ended": ended}
        if link is not None:
            answer["observations"] = link.report()
        _send(connection, answer)

    @staticmethod
    def _end_run(process, selector, pending) -> None:
        _end_everything(process)
        selector.close()
        for other in pending:
            other.close()
        process.stdin.close()

    def _drive_user(self, connection, request, folder, process, stderr) -> None:
        """Let QEMU work and stand still as the worker says, until it exits or the worker leaves. Then as `_drive`."""
        selector = selectors.DefaultSelector()
        pending: dict[socket.socket, tuple[bytearray, float]] = {}
        run = _UserRun(process, self.volume, request.part.profile)
        connection.setblocking(False)
        self.listener.setblocking(False)
        os.set_blocking(process.stdin.fileno(), False)
        selector.register(self.listener, selectors.EVENT_READ, "listener")
        ended = None
        try:
            while ended is None and process.poll() is None:
                for key, _ in selector.select(timeout=0.05):
                    if key.data == "listener":
                        self._accept(selector, pending)
                    else:
                        self._pending(selector, pending, key.fileobj)
                self._expire(selector, pending)
                ended = run.listen(connection)
                if os.fstat(stderr.fileno()).st_size > MAX_STDERR:
                    ended = ended or "exited"
                if request.part.profile == RENODE_STM32F4 and _oversized(folder, stderr, limit=MAX_OUTPUT):
                    ended = ended or "output-limit"
                run.stand_or_go()
                run.confirm(connection)
                self._flush(process, run.outgoing)
        finally:
            self._end_run(process, selector, pending)
        if ended == "closed":
            return
        if ended == "invalid":
            _send(connection, {"refused": "invalid"})
            return
        if request.part.profile == RENODE_STM32F4 and _oversized(folder, stderr, limit=MAX_OUTPUT):
            ended = ended or "output-limit"
        if ended is None:
            ended = self._finished_user(process, folder, stderr, request.end_ns)
        _send(connection, {"exit": process.returncode if process.returncode >= 0 else None, "ended": ended})

    @staticmethod
    def _finished_user(process, folder, stderr, end_ns: int) -> str:
        """How QEMU ended by itself. A SIGKILL did not come from here, so the kernel had no memory left."""
        execution, code = _execution(), process.returncode
        if code == -signal.SIGKILL:
            return "memory"
        outputs = [folder.stat(name) for name in execution.OUTPUTS]
        largest = _largest_file()
        is_full = largest != resource.RLIM_INFINITY and any(info and info.st_size >= largest for info in outputs)
        if code == -signal.SIGXFSZ or (code != 0 and is_full):
            return "output-limit"
        stderr.seek(0)
        said = stderr.read(MAX_STDERR)
        if code != 0 and any(word in said for word in OLD_IMAGE_WORDS):
            return OLD_IMAGE
        if code != 0 or not all(folder.regular(name) for name in execution.OUTPUTS):
            return "exited"
        return "complete" if execution.end_marker(end_ns).encode() in said.split(b"\n") else "exited"

    def _finished(self, process, folder, stderr, request, execution) -> str:
        code = process.returncode
        # A write past the file size limit fails inside QEMU, so an output at the limit means the run hit it.
        if (_oversized(folder, stderr) or code == -signal.SIGXFSZ
                or (code != 0 and _oversized(folder, stderr, limit=MAX_OUTPUT - 1))):
            return "output-limit"
        stderr.seek(0)
        said = stderr.read(MAX_STDERR)
        if code != 0 and any(word in said for word in OLD_IMAGE_WORDS):
            return OLD_IMAGE
        if code != 0 or not all(folder.regular(name) for name in execution.OUTPUTS):
            return "exited"
        return "complete" if execution.end_marker(request.end_ns).encode() in said.split(b"\n") else "exited"

    def _accept(self, selector, pending) -> None:
        """Accept at most MAX_PENDING connections in one pass, so that a flood cannot keep the run from its deadline."""
        for _ in range(MAX_PENDING):
            try:
                connection, _ = self.listener.accept()
            except (BlockingIOError, ConnectionAbortedError):
                return
            if len(pending) >= MAX_PENDING:
                connection.close()
                continue
            connection.setblocking(False)
            pending[connection] = (bytearray(), time.monotonic() + ANSWER_SECONDS)
            selector.register(connection, selectors.EVENT_READ, "pending")

    def _pending(self, selector, pending, connection) -> None:
        """A connection other than the run's: answer its first line, busy or ping, then close it."""
        data, _ = pending[connection]
        try:
            chunk = connection.recv(MAX_LINE)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""
        data += chunk
        if chunk and b"\n" not in data and len(data) <= MAX_LINE:
            return
        if chunk:
            self._answer_pending(connection, bytes(data))
        selector.unregister(connection)
        del pending[connection]
        connection.close()

    def _answer_pending(self, connection, data: bytes) -> None:
        try:
            message = decode(data)
        except ProtocolError:
            _send(connection, {"refused": "invalid"})
            return
        _send(connection, self._answer_about_itself(message) or {"refused": "busy"})

    def _expire(self, selector, pending) -> None:
        now = time.monotonic()
        for connection, (_, deadline) in list(pending.items()):
            if deadline <= now:
                selector.unregister(connection)
                del pending[connection]
                connection.close()

    def _commands(self, connection, buffer, outgoing, request) -> str:
        """Read control lines from the run's connection: "ok", "closed" (no answer) or "invalid"."""
        valid_command = _execution().valid_command
        try:
            chunk = connection.recv(MAX_LINE)
        except BlockingIOError:
            return "ok"
        except OSError:
            return "closed"
        if not chunk:
            return "closed"
        buffer.extend(chunk)
        while (end := buffer.find(b"\n")) >= 0:
            line = bytes(buffer[:end + 1])
            del buffer[:end + 1]
            if not request.part.control or not valid_command(line, profile=request.part.profile):
                return "invalid"
            outgoing.extend(line)
        if len(buffer) > MAX_LINE or len(outgoing) > MAX_LINE:
            return "invalid"
        return "ok"

    def _flush(self, process, outgoing: bytearray) -> None:
        if not outgoing:
            return
        try:
            count = os.write(process.stdin.fileno(), outgoing)
        except BlockingIOError:
            return
        except BrokenPipeError:
            outgoing.clear()
            return
        del outgoing[:count]


class SeatService(Service):
    """The service of an emulator that is one of several alike: it asks the worker for a seat and answers there.

    The files of a run lie in a folder of this container only. The worker gets them open, before the run starts.
    """

    def __init__(self, folder: Path, files: Path, binary: Path, renode_root: Path = RENODE_ROOT):
        super().__init__(files, binary, renode_root=renode_root)
        self._shared = Path(folder)
        self._name = uuid.uuid4().hex  # Only this process and its health check know it.
        self._root = os.open(files, _DIRECTORY)
        self._claim: seats.Claim | None = None

    def _supports_renode(self) -> bool:
        return True

    def open(self) -> None:
        self._claim = seats.claim(self._shared, self.volume, self._name)
        self.listener = self._claim.listener

    def serve(self) -> None:
        """Serve connections until one run has been done. When the worker goes, ask the next one for a seat."""
        while True:
            ready, _, _ = select.select([self.listener, self._claim.connection], [], [])
            if self._claim.connection in ready:
                seats.leave(self._claim, self.volume)
                self.open()
            elif self._serve_one():
                return

    def close(self) -> None:
        self._claim.give_back()

    def _run_folder(self, connection: socket.socket, run: str, inputs: tuple[str, ...], outputs: tuple[str, ...]) -> _Folder:
        folder = _SeatFolder(self._root, run)
        try:
            names = run_files(inputs, outputs)
            _blocking(connection)
            seats.send_files(connection, names, seats.make_files(folder.descriptor, names))
            if decode(read_line(connection, GO_SECONDS)) != {"go": True}:
                raise ProtocolError("the worker did not let the run go")
        except OSError as error:
            folder.close()
            raise ProtocolError("the files were not handed over") from error
        except BaseException:
            folder.close()
            raise
        return folder

    def _prepare_child(self, has_allowance: bool, profile: str = EMULATOR) -> Callable[[], None]:
        limit = super()._prepare_child(has_allowance, profile)

        def prepare() -> None:
            limit()
            confine.confine()

        return prepare

    def _answer_about_itself(self, message: dict) -> dict | None:
        if set(message) == _HEALTH_KEYS and message["schema"] == SCHEMA:
            return {**self.ready_answer(), "own": message["health"] == self._name}
        return super()._answer_about_itself(message)


def run_files(inputs: tuple[str, ...], outputs: tuple[str, ...]) -> list[str]:
    """The files that change hands. Beside its outputs QEMU has a clock. kisi must not wait for the QEMU helpers to load."""
    clock = [] if inputs == kisi.INPUTS else [_execution().CLOCK]
    return [*inputs, *outputs, *clock]


def _say(reason: str) -> None:
    """Why the service ends with code 1."""
    _log(f"emulator service ends with code 1: {reason}")


def _log(text: str) -> None:
    """One line on stderr, for `docker logs`. It must never fail itself."""
    line = text[:MAX_LINE].encode("ascii", "backslashreplace").replace(b"\n", b" ")
    try:
        os.write(2, line + b"\n")
    except OSError:
        pass


def _describe(error: BaseException) -> str:
    """An error with the last function and line of Trace's own code on its way."""
    way = traceback.extract_tb(error.__traceback__)
    place = next((frame for frame in reversed(way) if "tracecad" in Path(frame.filename).parts), way[-1])
    return f"{type(error).__name__} in {place.name}, line {place.lineno} of {Path(place.filename).name}: {error}"


def _left_processes(proc: Path = Path("/proc"), own: int | None = None) -> str:
    """The other processes of the container, as far as /proc shows them. Their names come from them, so they are quoted."""
    own = os.getpid() if own is None else own
    try:
        pids = sorted(int(entry) for entry in os.listdir(proc) if entry.isdecimal() and int(entry) != own)
    except OSError:
        return "unknown"
    found = []
    for pid in pids[:MAX_NAMED_PROCESSES]:
        folder = proc / str(pid)
        try:
            uid = folder.stat().st_uid
        except OSError:
            continue  # It has ended meanwhile.
        # `stat` holds the name in brackets, which may contain brackets itself, then the state.
        before, _, after = _read_text(folder / "stat").rpartition(")")
        name = _read_text(folder / "cmdline").replace("\0", " ").strip() or before.partition("(")[2]
        found.append(f"pid {pid} uid {uid} state {after.strip()[:1] or '?'} {name[:200]!r}")
    more = len(pids) - MAX_NAMED_PROCESSES
    return "; ".join(found + ([f"and {more} more"] if more > 0 else [])) or "none"


def _read_text(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8", "replace")
    except OSError:
        return ""


def _stuck() -> None:
    """Exit without answering. The run's connection is still open here, so the worker waits for the kernel's end."""
    os._exit(1)


def _reap_children(child) -> None:
    """Reap whatever has exited, without waiting; the run's child may be reaped here or by Popen, so both are recorded."""
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return
        if child is not None and pid == child.pid:
            child.returncode = os.waitstatus_to_exitcode(status)


def _stop_child(child) -> bool:
    if child is None:
        return True
    try:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=STOP_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def stop_container_processes(child=None) -> bool:
    """End every process of the container except PID 1; return whether none is left.

    Invariant: the run's connection reaches end-of-file only after every other process in the container is dead.
    PID 1 alone holds that descriptor (close-on-exec, and PID 1 is not dumpable), so a worker may rely on it.
    kill(-1) fails with ESRCH only when nothing but PID 1 is left; exec'd health checks are not our children, so
    waitpid's ECHILD proves nothing. Outside PID 1 only `child` is stopped.
    """
    if os.getpid() != 1:
        return _stop_child(child)
    deadline = time.monotonic() + STOP_SECONDS
    while True:
        try:
            os.kill(-1, signal.SIGKILL)
        except ProcessLookupError:
            return True
        except PermissionError:
            # Docker's startup process can still be unconfined.
            # A refused signal does not mean the container is empty.
            pass
        except OSError:
            return False
        _reap_children(child)
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


_NOT_ENDED = "the container still has other processes: "
_NOT_APART = ("This computer cannot keep emulators apart from each other (no seccomp), so none starts. With the published image "
              "on an ARM computer, build Trace there. See docs/hosting.md.")


def _end_everything(child=None) -> None:
    """Return only when nothing else is left; a failure or an error here ends PID 1 with the connection still open."""
    confirmed, reason = False, _NOT_ENDED
    try:
        confirmed = stop_container_processes(child)
    except BaseException as error:
        reason = f"{_describe(error)}; left: "
        raise
    finally:
        if not confirmed:
            try:
                _say(reason + _left_processes())
            finally:
                _stuck()


def wait_out_restart_delay(started: float) -> None:
    """As PID 1: live long enough that Docker restarts the container at once, however short the runs are."""
    if os.getpid() == 1:
        time.sleep(max(0.0, started + MIN_LIFE_SECONDS - time.monotonic()))


def check(volume: Path) -> int:
    """Health check: the socket answers a ping from a ready service that supports at least one pair."""
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.settimeout(PING_SECONDS)
        connection.connect(str(Path(volume) / SOCKET))
        connection.sendall(encode({"schema": SCHEMA, "ping": True}))
        answer = decode(read_line(connection, PING_SECONDS))
    except (OSError, ProtocolError):
        return 1
    finally:
        connection.close()
    supports = answer.get("supports")
    return 0 if answer.get("ready") is True and type(supports) is list and supports else 1


def _terminate(_signum, _frame):
    """End everything before the stack unwinds and closes a run's connection; firmware may send these signals too."""
    for signum in _TERMINATION:
        signal.signal(signum, signal.SIG_IGN)
    _end_everything()
    raise SystemExit(0)


def _end_on_termination() -> None:
    for signum in _TERMINATION:
        signal.signal(signum, _terminate)


def _wait_without_work() -> NoReturn:
    """Stay without a seat until a signal ends the service, so that Docker does not start it again and again."""
    _end_on_termination()
    _log(f"emulator service waits without work: {_NOT_APART}")
    while True:
        signal.pause()


def main(argv: list[str] | None = None) -> int:
    """The volume comes from TRACE_EMULATOR_DIR; only --check is an option. With TRACE_EMULATOR_FILES it takes a seat."""
    parser = argparse.ArgumentParser(prog="python -m tracecad.firmware.emulator_service")
    parser.add_argument("--check", action="store_true", help="health check of the running service")
    args = parser.parse_args(argv)
    volume = Path(os.environ.get("TRACE_EMULATOR_DIR") or VOLUME)
    if args.check:
        return check(volume)
    files = os.environ.get("TRACE_EMULATOR_FILES")
    started = time.monotonic()
    if files and not confine.is_possible():
        if emulator_health.is_emulated():
            _wait_without_work()
        _say(_NOT_APART)
        return 1
    if not _harden():
        _say("the process could not be protected from others of its user")
        return 1
    _end_on_termination()
    try:
        service = SeatService(volume, Path(files), Path(BINARY)) if files else Service(volume, Path(BINARY))
        service.open()
        service.serve()
        service.close()
        stopped = stop_container_processes()
        if stopped:
            wait_out_restart_delay(started)
        else:
            _say(_NOT_ENDED + _left_processes())
    except (OSError, ProtocolError) as error:
        _say(_describe(error))
        return 1
    except SystemExit:
        stop_container_processes()
        return 0
    return 0 if stopped else 1


if __name__ == "__main__":
    sys.exit(main())
