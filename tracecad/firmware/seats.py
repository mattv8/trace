"""Seats: how emulators that are all alike come to the places of the worker, and how the files of a run change hands.

All emulators and the worker share one folder that only the worker can write. The worker listens there and hands an
emulator that asks a listening socket: its seat. The connection stays open and is the claim, so a seat is free as soon as
its emulator is gone. The files of a run lie in the emulator's own container; the worker gets open descriptors of them.

Nobody may lock or wait for anything in the shared folder, because every emulator could do that too.
"""

import array
import ctypes
import fcntl
import io
import logging
import os
import re
import selectors
import socket
import stat
import struct
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from tracecad.firmware.protocol import MAX_LINE, SCHEMA, ProtocolError, decode, encode

logger = logging.getLogger("tracecad.firmware.seats")

RECEPTION = "reception.sock"
SEAT_FILE = "seat"  # In the emulator's own folder: its seat and its name, for the health check.
ANSWER_SECONDS = 5
SEARCH_SECONDS = 0.25  # Between two questions of an emulator to a reception that is not there.
COMPLAINT_SECONDS = 60  # Between two lines in the log of an emulator that gets no proper answer.
FULL_SECONDS = 10  # Between two questions of an emulator for which there was no seat.
LOST_SECONDS = 60  # After this time a seat does not wait for the emulator that had it.
LOOK_SECONDS = 0.25
MOST_NAMES = 64
MOST_ROOM = 64 * 1024 * 1024  # The bytes and files that an emulator's folder may hold, as the Compose file sets them.
MOST_FILES = 64
_MOST_DESCRIPTORS = 7  # Of one line: the files of a run.
_PIECE = 1024 * 1024
_BACKLOG = 8
_GUESTS_BACKLOG = 128
_TMPFS = 0x01021994
_HOST = re.compile(r"[A-Za-z0-9._-]{1,64}", re.ASCII)
_LINUX = sys.platform == "linux"


def seat_socket(number: int) -> str:
    return f"seat-{number}.sock"


# Lines that carry descriptors

class Patience:
    """How long to go on waiting. `look` is called every LOOK_SECONDS meanwhile, and may raise to end it."""

    def __init__(self, until: float, look: Callable[[], object] = lambda: None):
        self.until, self.look = until, look
        self._next_look = time.monotonic() + LOOK_SECONDS

    def next(self) -> float:
        """The seconds until the next look. Raises TimeoutError when the time is over."""
        now = time.monotonic()
        if now >= self._next_look:
            self.look()
            self._next_look = now + LOOK_SECONDS
        remaining = self.until - now
        if remaining <= 0:
            raise TimeoutError("not in time")
        return min(remaining, LOOK_SECONDS)


def take_message(connection: socket.socket, patience: Patience, belonging: Callable[[dict], int]) -> tuple[dict, list[int]]:
    """One line and the descriptors that came with it, which are the caller's to close.

    `belonging` says how many belong to a line, and raises for one that is not expected. Whatever goes wrong, nothing that
    was received stays open.
    """
    data, descriptors = bytearray(), []
    try:
        while not data.endswith(b"\n"):
            connection.settimeout(patience.next())
            try:
                chunk, is_cut = _receive(connection, MAX_LINE, descriptors)
            except TimeoutError:
                continue
            if is_cut or len(descriptors) > _MOST_DESCRIPTORS:
                raise ProtocolError("too many files")
            if not chunk:
                raise ProtocolError("connection closed")
            data += chunk
            if len(data) > MAX_LINE or b"\n" in data[:-1]:
                raise ProtocolError("more than one line")
        message = decode(bytes(data))
        if len(descriptors) != belonging(message):
            raise ProtocolError("wrong number of files")
        return message, descriptors
    except BaseException:
        _close_all(descriptors)
        raise


def _receive(connection: socket.socket, size: int, descriptors: list[int], flags: int = 0) -> tuple[bytes, bool]:
    """One chunk, and whether there was no room for all descriptors that came with it. The others go into `descriptors`."""
    room = socket.CMSG_SPACE((_MOST_DESCRIPTORS + 1) * array.array("i").itemsize)
    chunk, extras, answered, _ = connection.recvmsg(size, room, flags | getattr(socket, "MSG_CMSG_CLOEXEC", 0))
    received = _descriptors_in(extras)
    descriptors += received
    if not hasattr(socket, "MSG_CMSG_CLOEXEC"):
        for descriptor in received:
            os.set_inheritable(descriptor, False)
    return chunk, bool(answered & socket.MSG_CTRUNC)


def _descriptors_in(extras) -> list[int]:
    found = array.array("i")
    for level, kind, data in extras:
        if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
            found.frombytes(data[:len(data) - len(data) % found.itemsize])
    return found.tolist()


def _close_all(descriptors: list[int]) -> None:
    while descriptors:
        os.close(descriptors.pop())


class PlainConnection(socket.socket):
    """A connection of the worker to a seat. A descriptor beside a line that carries none is an error.

    After `shutdown` nobody listens to the answers any more. The files of an emulator that was late may be among them.
    """

    def __init__(self, seconds: float):
        super().__init__(socket.AF_UNIX, socket.SOCK_STREAM)
        self.until = time.monotonic() + seconds
        self.settimeout(seconds)
        self._discards = False

    def shutdown(self, how: int) -> None:
        self._discards = True
        super().shutdown(how)

    def recv(self, size: int, flags: int = 0) -> bytes:
        unwanted: list[int] = []
        chunk, is_cut = _receive(self, size, unwanted, flags)
        has_files = is_cut or bool(unwanted)
        _close_all(unwanted)
        if has_files and not self._discards:
            raise ConnectionError("a file that nobody asked for")
        return chunk


# The worker's side of the seats

class Seating:
    """Which seat an emulator gets: its own one again, but none stays empty for long."""

    def __init__(self, seats: int, now: float):
        self._free = dict.fromkeys(range(1, seats + 1), now)  # Since when.
        self._had: dict[str, int] = {}  # The last seat of each host, the host seated last at the end.

    def choose(self, host: str, now: float) -> int | None:
        """The seat for this host, or None when all are taken. It stays free until `take`."""
        if not self._free:
            return None
        # At the start all are free since then. The highest numbers are the roles that exist only once.
        longest = min(self._free, key=lambda number: (self._free[number], -number))
        if now - self._free[longest] > LOST_SECONDS:
            return longest
        own = self._had.get(host)
        return own if own in self._free else longest

    def take(self, number: int) -> float:
        """Take the seat out of the free ones. Returns since when it was free, for `put_back`."""
        return self._free.pop(number)

    def remember(self, host: str, number: int) -> None:
        self._had.pop(host, None)
        self._had[host] = number
        if len(self._had) > MOST_NAMES:
            del self._had[next(iter(self._had))]

    def put_back(self, number: int, since: float) -> None:
        self._free[number] = since


@dataclass(eq=False)
class _Guest:
    """A connection to the reception. It has said nothing yet, or was offered a seat, or has one."""

    connection: socket.socket
    until: float | None  # None once it has a seat.
    data: bytearray = field(default_factory=bytearray)
    host: str = ""
    seat: int | None = None
    free_since: float = 0.0
    path: Path | None = None  # Of the socket that was made for it.
    listener: socket.socket | None = None  # That socket, until the emulator says that it has it.


class Reception(threading.Thread):
    """Hands out the seats of one folder, in a thread that never waits for one emulator only.

    Only the worker that holds the store may open it: it removes whatever an earlier one has left there.
    """

    def __init__(self, folder: Path, seats: int):
        super().__init__(name="firmware-reception", daemon=True)
        self._folder, self._seats = Path(folder), seats
        self._seating = Seating(seats, time.monotonic())
        self._guests: dict[socket.socket, _Guest] = {}
        self._made = 0  # Sockets so far. Each one gets a name that no earlier one had.
        self._closing = threading.Event()

    def open(self) -> None:
        """Clear the folder, so that no seat of an earlier reception can be reached, then listen."""
        for entry in os.scandir(self._folder):
            if not entry.is_dir(follow_symlinks=False):
                os.unlink(entry.path)
        self._listener = self._listen(".reception", _GUESTS_BACKLOG)
        self._listener.setblocking(False)
        os.rename(self._folder / ".reception", self._folder / RECEPTION)
        self.start()

    def close(self) -> None:
        """Take all seats back. Returns when nothing of this reception is in the folder any more."""
        self._closing.set()
        if self.ident is not None:
            self.join()

    def run(self) -> None:
        with selectors.DefaultSelector() as self._selector:
            self._selector.register(self._listener, selectors.EVENT_READ)
            try:
                while not self._closing.is_set():
                    self._step()
            finally:
                for guest in list(self._guests.values()):
                    self._dismiss(guest)
                self._listener.close()
                (self._folder / RECEPTION).unlink(missing_ok=True)

    def _step(self) -> None:
        for key, _ in self._selector.select(LOOK_SECONDS):
            if key.fileobj is self._listener:
                self._admit()
            else:
                self._hear(self._guests[key.fileobj])
        now = time.monotonic()
        for guest in list(self._guests.values()):
            if guest.until is not None and guest.until <= now:
                self._dismiss(guest)

    def _listen(self, name: str, backlog: int) -> socket.socket:
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            path = self._folder / name
            path.unlink(missing_ok=True)
            listener.bind(str(path))
            path.chmod(0o600)
            listener.listen(backlog)
        except BaseException:
            listener.close()
            raise
        return listener

    def _admit(self) -> None:
        try:
            connection, _ = self._listener.accept()
        except (BlockingIOError, ConnectionAbortedError):
            return
        if len(self._guests) >= 2 * self._seats + 8:
            connection.close()
            return
        connection.setblocking(False)
        self._guests[connection] = _Guest(connection, time.monotonic() + ANSWER_SECONDS)
        self._selector.register(connection, selectors.EVENT_READ)

    def _hear(self, guest: _Guest) -> None:
        unwanted: list[int] = []
        try:
            chunk, is_cut = _receive(guest.connection, MAX_LINE, unwanted)
        except BlockingIOError:
            return
        except OSError:
            chunk, is_cut = b"", False
        has_files = is_cut or bool(unwanted)
        _close_all(unwanted)
        guest.data += chunk
        try:
            if not chunk or has_files or guest.until is None or len(guest.data) > MAX_LINE:
                raise ProtocolError("gone, or says more than it may")
            if b"\n" in guest.data:
                message = decode(bytes(guest.data))
                guest.data.clear()
                self._obey(guest, message)
        except ProtocolError:
            self._dismiss(guest)

    def _obey(self, guest: _Guest, message: dict) -> None:
        if guest.seat is None:
            guest.host = _host_that_asks(message)
            self._offer(guest)
        elif message == {"taken": guest.seat}:
            guest.listener.close()  # Before anybody can call: from now on only the emulator has it.
            published = self._folder / seat_socket(guest.seat)
            os.rename(guest.path, published)
            guest.path, guest.until = published, None
            self._seating.remember(guest.host, guest.seat)
        else:
            raise ProtocolError("not the answer to the offer")

    def _offer(self, guest: _Guest) -> None:
        """Send a seat, or say that there is none: nobody waits in here and keeps out one that comes back."""
        seat = self._seating.choose(guest.host, time.monotonic())
        if seat is None:
            with suppress(OSError):
                guest.connection.send(encode({"full": self._seats}))
            self._dismiss(guest)
            return
        self._made += 1
        name = f".seat-{seat}.{self._made}"
        # Stays open here until the answer: macOS spoils a listening socket on its way that nobody else has open.
        guest.listener = self._listen(name, _BACKLOG)
        guest.seat, guest.free_since, guest.path = seat, self._seating.take(seat), self._folder / name
        guest.until = time.monotonic() + ANSWER_SECONDS
        line = encode({"seat": seat})
        try:
            sent = socket.send_fds(guest.connection, [line], [guest.listener.fileno()])
        except OSError:
            sent = 0
        if sent != len(line):
            self._dismiss(guest)

    def _dismiss(self, guest: _Guest) -> None:
        """End the connection. Its seat is free from now on, or as if it had never been offered."""
        del self._guests[guest.connection]
        self._selector.unregister(guest.connection)
        if guest.seat is not None:
            guest.listener.close()
            guest.path.unlink(missing_ok=True)
            self._seating.put_back(guest.seat, time.monotonic() if guest.until is None else guest.free_since)
        guest.connection.close()


def _host_that_asks(message: dict) -> str:
    if set(message) != {"schema", "seat", "host"} or message["schema"] != SCHEMA or message["seat"] is not True:
        raise ProtocolError("does not ask for a seat")
    host = message["host"]
    if type(host) is not str or not _HOST.fullmatch(host):
        raise ProtocolError("invalid host")
    return host


# The emulator's side of the seats

@dataclass(frozen=True)
class Claim:
    """A seat that this emulator holds until its connection to the reception ends."""

    number: int
    listener: socket.socket
    connection: socket.socket

    def give_back(self) -> None:
        self.listener.close()
        self.connection.close()


class _Full(Exception):
    def __init__(self, seats: int):
        super().__init__("The only place is" if seats == 1 else f"All {seats} places are")


def claim(folder: Path, files: Path, name: str) -> Claim:
    """Ask for a seat until there is one. `name` goes into the folder `files`, where the health check finds it."""
    has_said, next_complaint = False, 0.0
    while True:
        try:
            return _ask(Path(folder), Path(files), name)
        except _Full as full:
            if not has_said:
                logger.warning("%s taken. This emulator waits.", full)
                has_said = True
            time.sleep(FULL_SECONDS)
        except (FileNotFoundError, ConnectionRefusedError):
            time.sleep(SEARCH_SECONDS)  # There is no worker yet.
        except (OSError, ProtocolError) as error:
            if time.monotonic() >= next_complaint:
                logger.warning("This emulator has no place yet and tries again: %s: %s", type(error).__name__, error)
                next_complaint = time.monotonic() + COMPLAINT_SECONDS
            time.sleep(SEARCH_SECONDS)


def leave(claimed: Claim, files: Path) -> None:
    """Give a seat back whose reception has gone, so that the next one can be asked for."""
    (Path(files) / SEAT_FILE).unlink(missing_ok=True)
    claimed.give_back()


def _ask(folder: Path, files: Path, name: str) -> Claim:
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        patience = Patience(time.monotonic() + ANSWER_SECONDS)
        connection.settimeout(ANSWER_SECONDS)
        connection.connect(str(folder / RECEPTION))
        connection.sendall(encode({"schema": SCHEMA, "seat": True, "host": _own_host()}))
        message, descriptors = take_message(connection, patience, _belonging_to_offer)
        if not descriptors:
            raise _Full(message["full"])
        number = message["seat"]
        listener = socket.socket(fileno=descriptors[0])
        try:
            _check_listener(listener)
            (files / SEAT_FILE).write_text(f"{number} {name}", encoding="ascii")
            connection.sendall(encode({"taken": number}))
        except BaseException:
            listener.close()
            raise
        return Claim(number, listener, connection)
    except BaseException:
        connection.close()
        raise


def _own_host() -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "-", socket.gethostname())[:64] or "emulator"


def _belonging_to_offer(message: dict) -> int:
    for key, count in (("seat", 1), ("full", 0)):
        if set(message) == {key} and type(message[key]) is int and 1 <= message[key] <= 99:
            return count
    raise ProtocolError("not an offer")


def _check_listener(listener: socket.socket) -> None:
    if (listener.family, listener.type) != (socket.AF_UNIX, socket.SOCK_STREAM):
        raise ProtocolError("not a seat")
    if _LINUX and not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN):
        raise ProtocolError("not a seat")


# The files of a run

def was_opened(info: os.stat_result) -> bool:
    """Whether QEMU or kisi has opened this output. It is there before, with the modification time 0.

    Opening it with O_TRUNC, as they do, sets the time, also when nothing is ever written.
    """
    return stat.S_ISREG(info.st_mode) and info.st_mtime_ns != 0


def make_files(root: int, names: Sequence[str]) -> list[int]:
    """Create the empty files of a run in an open folder, for the worker to read and write."""
    descriptors = []
    try:
        for name in names:
            flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
            descriptors.append(os.open(name, flags, 0o600, dir_fd=root))
            os.utime(descriptors[-1], ns=(0, 0))
    except BaseException:
        _close_all(descriptors)
        raise
    return descriptors


def send_files(connection: socket.socket, names: Sequence[str], descriptors: list[int]) -> None:
    """Hand the files over. They are closed here in every case."""
    try:
        line = encode({"files": list(names)})
        if socket.send_fds(connection, [line], descriptors) != len(line):
            raise ProtocolError("the files were not taken")
    finally:
        _close_all(descriptors)


class HandedOver:
    """The files of one attempt in the hands of the worker, who trusts neither their length nor who else has them."""

    def __init__(self, names: Sequence[str], descriptors: list[int]):
        """Takes the descriptors over and closes them when they are not what was asked for."""
        self._descriptors = dict(zip(names, descriptors, strict=True))
        self._freed = dict.fromkeys(names, 0)
        try:
            _check_files(descriptors)
            _check_room(descriptors[0])
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        while self._descriptors:
            os.close(self._descriptors.popitem()[1])

    def descriptor(self, name: str) -> int:
        return self._descriptors[name]

    def write(self, name: str, data: bytes, patience: Patience) -> None:
        """Write a whole input, or raise TimeoutError."""
        view, at = memoryview(data), 0
        while at < len(view):
            patience.next()
            written = os.pwrite(self._descriptors[name], view[at:at + _PIECE], at)
            if not written:
                time.sleep(0.01)
            at += written

    def stat(self, name: str) -> os.stat_result | None:
        """None while nobody has opened the file. Raises as `look` does."""
        info = self.look(name)
        return info if was_opened(info) else None

    def look(self, name: str) -> os.stat_result:
        """The file as it is now. Raises when it claims to be longer than its folder has room for."""
        info = os.fstat(self._descriptors[name])
        if info.st_size - self._freed[name] > MOST_ROOM:
            raise ValueError(f"invalid {name}")
        return info

    def open(self, name: str) -> "Reader":
        if self.stat(name) is None:
            raise FileNotFoundError(name)
        return Reader(self, name)

    def free(self, name: str, length: int) -> None:
        """Say that the first bytes of a file hold no room any more."""
        self._freed[name] = max(self._freed[name], length)


class Reader(io.RawIOBase):
    """Reads a file from a position of its own. The descriptor stays open when this is closed."""

    def __init__(self, files: HandedOver, name: str):
        super().__init__()
        self._files, self._name, self._at = files, name, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def fileno(self) -> int:
        return self._files.descriptor(self._name)

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        start = {os.SEEK_SET: 0, os.SEEK_CUR: self._at}[whence]
        self._at = start + offset
        return self._at

    def readinto(self, buffer) -> int:
        """What comes after the length that was looked at waits for the next reading."""
        left = max(0, self._files.look(self._name).st_size - self._at)
        count = os.preadv(self.fileno(), [memoryview(buffer)[:left]], self._at)
        self._at += count
        return count


def _check_files(descriptors: list[int]) -> None:
    infos = [os.fstat(descriptor) for descriptor in descriptors]
    # First what they are: a socket or a pipe has no size.
    if not all(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_size == 0 and not was_opened(info)
               for info in infos):
        raise ProtocolError("not the empty files of a run")
    if len({info.st_ino for info in infos}) != len(infos) or len({info.st_dev for info in infos}) != 1:
        raise ProtocolError("not different files of one folder")
    if any(fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDWR for descriptor in descriptors):
        raise ProtocolError("files that cannot be read and written")


def _check_room(descriptor: int) -> None:
    """The files must lie in a small tmpfs, so that they cannot fill anything else, whatever happens to them later."""
    if not _LINUX:
        return
    said = ctypes.create_string_buffer(256)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.fstatfs(descriptor, said):
        raise OSError(ctypes.get_errno(), "fstatfs")
    kind, = struct.unpack_from("@l", said)
    room = os.fstatvfs(descriptor)
    if kind != _TMPFS or not 0 < room.f_blocks * room.f_frsize <= MOST_ROOM or not 0 < room.f_files <= MOST_FILES:
        raise ProtocolError("files outside of a small tmpfs")


def hand_over(connection: socket.socket, names: Sequence[str], inputs: Mapping[str, bytes],
              patience: Patience) -> HandedOver | dict:
    """After the request: take the files, fill in the inputs and let the emulator go. A refusal is returned as it came."""
    def belonging(message: dict) -> int:
        if message == {"files": list(names)}:
            return len(names)
        if set(message) == {"refused"} and type(message["refused"]) is str:
            return 0
        raise ProtocolError("neither files nor a refusal")

    message, descriptors = take_message(connection, patience, belonging)
    if not descriptors:
        return message
    files = HandedOver(names, descriptors)
    try:
        for name, data in inputs.items():
            files.write(name, data, patience)
        connection.settimeout(patience.next())
        connection.sendall(encode({"go": True}))
    except BaseException:
        files.close()
        raise
    return files
