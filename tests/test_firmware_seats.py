"""Seats for emulators that are all alike, and the files of a run that change hands: real sockets and processes."""

import array
import errno
import heapq
import json
import os
import random
import select
import shutil
import signal
import socket
import stat
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections import defaultdict
from contextlib import contextmanager, suppress
from pathlib import Path

import pytest
from firmware_stub import STUB, start_seat_service, wait_for_pid
from kisi_stub import Stub

from tracecad import impedance
from tracecad.firmware import (
    emulator_health,
    emulator_service,
    execution,
    kisi,
    seats,
    worker,
)
from tracecad.firmware.protocol import SCHEMA, ProtocolError, encode
from tracecad.sim.allowance import Ended

RUN = "a" * 32
NAME = "0" * 32
FILES = [*execution.INPUTS, *execution.OUTPUTS, execution.CLOCK]
KISI_INPUTS = {**dict.fromkeys(kisi.INPUTS, b"{}"), kisi.NAMES: b'["A"]',
               kisi.CLASSES[0]: b'{"net_settings": {"netclass_assignments": {"x0": ["c0_50Z"]}}}'}
# The filter works when the emulator starts, and not any more when a child needs it.
NO_FILTER_LATER = "confine.is_possible = lambda: True\ndef fail(): raise confine.Unconfined(38, 'no')\nconfine.confine = fail"
LINUX = sys.platform == "linux"
ROOM_CHECK = seats._check_room
RECEPTIONS: list[seats.Reception] = []  # Of the test that runs. Outside of tests they are in another process.


@pytest.fixture(autouse=True)
def any_file_system(monkeypatch):
    """Outside of a container no small tmpfs is at hand for the files."""
    monkeypatch.setattr(seats, "_check_room", lambda _descriptor: None)
    monkeypatch.setattr(execution, "_EOF_GRACE_SECONDS", 0)


@pytest.fixture
def short():
    """A directory whose sockets fit the limit for their path."""
    path = Path(tempfile.mkdtemp(prefix="st-"))
    (path / "all").mkdir()
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def shared(short):
    return short / "all"


@pytest.fixture
def reception(shared):
    def make(count=1):
        RECEPTIONS.append(seats.Reception(shared, count))
        RECEPTIONS[-1].open()
        return RECEPTIONS[-1]

    yield make
    while RECEPTIONS:
        RECEPTIONS.pop().close()


@pytest.fixture
def emulator(short, tmp_path):
    """Starts an emulator with a folder of its own around a stand-in for QEMU."""
    started = []

    def start(mode="complete", host="a", *arguments, **options):
        binary = options.pop("binary", tmp_path / f"qemu-{mode}")
        # Replaced in one step: an earlier emulator may be reading it, and keeps the digest of what it finds.
        draft = binary.with_name(f".{binary.name}")
        draft.write_text(STUB.format(python=sys.executable, mode=mode, pidfile=str(start.pidfile)))
        draft.chmod(0o755)
        os.replace(draft, binary)
        files = Path(tempfile.mkdtemp(prefix="own-", dir=short))
        prepare = "import faulthandler, signal; faulthandler.register(signal.SIGUSR1)\n" + options.pop("prepare", "")
        process = start_seat_service(short / "all", files, binary, host, *arguments, prepare=prepare, **options)
        process.files, process.binary = files, binary
        started.append(process)
        return process

    start.pidfile = tmp_path / "pid"
    yield start
    for process in started:
        process.kill()
        process.wait(timeout=10)


def wait_until(condition, seconds=30.0):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "not in time"
        time.sleep(0.01)


def place(shared, number=1):
    return execution.Place(f"service-{number}", shared, frozenset(), shared / seats.seat_socket(number))


def backend_for(shared, process, number=1):
    backend = execution.service_backend(place(shared, number), process.binary, shared.parent / "store")
    try:
        wait_until(lambda: process.poll() is not None or backend.idle())
        assert process.poll() is None
    except AssertionError:
        pytest.fail(f"The emulator does not answer. {what_it_does(process)} In the folder: {names_in(shared)}")
    assert backend.hold()  # Its lock stays open from now on.
    return backend


def what_it_does(process):
    """Ends an emulator that does not answer, and says where it was and what it wrote."""
    if process.poll() is None:
        process.send_signal(signal.SIGUSR1)
        time.sleep(1)
        process.kill()
    return f"Exit code {process.wait(timeout=10)}, output:\n{process.stderr.read().decode()}"


def is_healthy(shared, process):
    try:
        emulator_health.check(shared, process.files)
    except (OSError, emulator_health.Unhealthy):
        return False
    return True


def open_descriptors():
    """Each open descriptor with the file behind it. Without the connections of emulators to the reception."""
    guests = {guest.connection.fileno() for each in RECEPTIONS for guest in list(each._guests.values())}
    found = set()
    for descriptor in {int(name) for name in os.listdir("/proc/self/fd" if LINUX else "/dev/fd")} - guests:
        with suppress(OSError):  # Closed meanwhile, as the one that listed them.
            info = os.fstat(descriptor)
            found.add((descriptor, stat.S_IFMT(info.st_mode), info.st_dev, info.st_ino))
    return found


@contextmanager
def nothing_left_open(seconds=10.0):
    """Nothing is open afterwards that was not open before. Others may close what is theirs meanwhile: earlier tests, and
    the reception, which opens and closes connections in a thread of its own."""
    before = open_descriptors()
    yield
    with suppress(AssertionError):
        wait_until(lambda: open_descriptors() <= before, seconds)
    assert open_descriptors() - before == set()


def test_the_check_finds_what_is_left_open_and_allows_others_to_close():
    kept, others = [os.open(os.devnull, os.O_RDONLY)], [os.open(os.devnull, os.O_RDONLY) for _ in range(3)]
    with nothing_left_open():
        while others:
            os.close(others.pop())
    for leak in (lambda: os.dup(kept[0]), lambda: os.open(os.devnull, os.O_RDONLY), lambda: socket.socket(socket.AF_UNIX).detach()):
        with pytest.raises(AssertionError), nothing_left_open(seconds=0.1):
            others.append(os.open(os.devnull, os.O_RDONLY))
            kept.append(leak())
            os.close(others.pop())
    for descriptor in kept:
        os.close(descriptor)


# --- which seat ----------------------------------------------------------------------------------

def seat_all(seating, hosts, now=0.0):
    given = []
    for host in hosts:
        number = seating.choose(host, now)
        seating.take(number)
        seating.remember(host, number)
        given.append(number)
    return given


def test_the_roles_that_exist_once_get_the_first_emulators():
    seating = seats.Seating(7, 0.0)
    assert seat_all(seating, "abcdefg") == [7, 6, 5, 4, 3, 2, 1]
    assert seating.choose("h", 1.0) is None


def test_an_emulator_gets_its_own_seat_back():
    seating = seats.Seating(7, 0.0)
    seat_all(seating, "abcdefg")
    seating.put_back(6, 100.0)  # The one of b.
    seating.put_back(7, 105.0)  # The one of a, which comes back first.
    assert seating.choose("a", 106.0) == 7
    seating.take(7)
    assert seating.choose("b", 111.0) == 6


def test_a_new_emulator_gets_the_seat_that_has_been_free_the_longest():
    seating = seats.Seating(3, 0.0)
    seat_all(seating, "abc")
    for number, now in ((2, 10.0), (3, 11.0), (1, 12.0)):
        seating.put_back(number, now)
    assert seating.choose("new", 13.0) == 2


def test_no_seat_waits_longer_than_a_minute_for_its_emulator():
    seating = seats.Seating(3, 0.0)
    seat_all(seating, "abc")
    seating.put_back(1, 100.0)
    seating.put_back(2, 101.0)
    seating.put_back(3, 155.0)
    assert seating.choose("a", 160.0) == 3
    assert seating.choose("a", 160.1) == 1


def test_two_emulators_with_one_name_get_two_seats():
    seating = seats.Seating(2, 0.0)
    assert seat_all(seating, "aa") == [2, 1]
    seating.put_back(1, 10.0)
    assert seating.choose("a", 11.0) == 1


def test_an_offer_that_nobody_took_changes_no_order():
    seating = seats.Seating(3, 0.0)
    seat_all(seating, "abc")
    seating.put_back(2, 10.0)
    seating.put_back(1, 11.0)
    seating.put_back(2, seating.take(2))
    assert seating.choose("new", 12.0) == 2


def test_only_so_many_names_are_remembered():
    seating = seats.Seating(1, 0.0)
    for number in range(100):
        seating.remember(str(number), 1)
    assert len(seating._had) == seats.MOST_NAMES and "99" in seating._had and "0" not in seating._had


class _OwnSeats:
    """An older Compose file: every emulator has a volume of its own."""

    def __init__(self, hosts):
        self.own = {host: number for number, host in enumerate(hosts, 1)}

    def choose(self, host, _now):
        return self.own[host]


def gaps_of(seating, hosts, hours, seed=1):
    """How long each seat stays empty between two emulators, in a stack that is always busy."""
    dice, events, order = random.Random(seed), [], 0
    empty_since, gaps, born = {}, defaultdict(list), {}

    def works(seat):
        return dice.choice([0.3, 1, 5]) if seat == 5 else dice.choice([2, 30, 300])

    def push(at, kind, host, seat=None):
        nonlocal order
        order += 1
        heapq.heappush(events, (at, order, kind, host, seat))

    for host in hosts:
        push(0.0, "comes", host)
    while events[0][0] < hours * 3600:
        now, _, kind, host, seat = heapq.heappop(events)
        if kind == "comes":
            seat = seating.choose(host, now)
            if isinstance(seating, seats.Seating):
                seating.take(seat)
                seating.remember(host, seat)
            if seat in empty_since:
                gaps[seat].append(now - empty_since[seat])
            born[host] = now
            push(now + dice.expovariate(1) + works(seat), "goes", host, seat)
        else:
            empty_since[seat] = now
            if isinstance(seating, seats.Seating):
                seating.put_back(seat, now)
            push(max(now, born[host] + emulator_service.MIN_LIFE_SECONDS) + 0.5, "comes", host)
    return gaps


def test_no_role_waits_longer_for_its_emulator_than_with_volumes_of_their_own():
    hosts = "abcdefg"
    old, new = gaps_of(_OwnSeats(hosts), hosts, 4), gaps_of(seats.Seating(7, 0.0), hosts, 4)
    for seat in range(1, 8):
        assert max(new[seat]) <= emulator_service.MIN_LIFE_SECONDS + 0.5
        assert statistics.median(new[seat]) <= statistics.median(old[seat]) + 0.1


# --- the reception ---------------------------------------------------------------------------------

class Guest:
    """Somebody at the reception who says what the test wants."""

    def __init__(self, shared, host="a"):
        self.connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.connection.settimeout(10)
        self.connection.connect(str(shared / seats.RECEPTION))
        self.host = host

    def ask(self):
        self.say({"schema": SCHEMA, "seat": True, "host": self.host})
        message, descriptors = seats.take_message(self.connection, patience(10), seats._belonging_to_offer)
        self.connection.settimeout(10)
        self.listener = socket.socket(fileno=descriptors[0]) if descriptors else None
        return message

    def say(self, message):
        self.connection.sendall(encode(message))

    def sit(self):
        number = self.ask()["seat"]
        self.say({"taken": number})
        return number

    def is_sent_away(self):
        with suppress(ConnectionResetError):
            return self.connection.recv(1) == b""
        return True

    def leave(self):
        self.connection.close()
        if self.listener:
            self.listener.close()


def patience(seconds, look=lambda: None):
    return seats.Patience(time.monotonic() + seconds, look)


def names_in(shared):
    return sorted(os.listdir(shared))


def test_a_seat_is_published_only_after_the_acknowledgement(shared, reception):
    reception()
    guest = Guest(shared)
    assert guest.ask() == {"seat": 1}
    time.sleep(0.1)
    assert "seat-1.sock" not in names_in(shared)
    guest.say({"taken": 1})
    wait_until(lambda: "seat-1.sock" in names_in(shared))
    assert (shared / "seat-1.sock").stat().st_mode & 0o777 == 0o600
    guest.leave()


def wake_the_clean_up_of_the_kernel():
    """Closes a socket with a file in it that nobody has received."""
    here, there = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with open(os.devnull) as file:
        socket.send_fds(here, [b"x"], [file.fileno()])
    here.close()
    there.close()
    time.sleep(0.05)  # It works beside this process.


def test_a_seat_that_is_received_late_works(shared, reception):
    """The clean-up of macOS spoils a listening socket on its way when nobody else has it open."""
    reception()
    guest = Guest(shared)
    guest.say({"schema": SCHEMA, "seat": True, "host": guest.host})
    assert select.select([guest.connection], [], [], 10)[0]
    time.sleep(0.05)  # Whatever the reception does after sending is done.
    wake_the_clean_up_of_the_kernel()
    message, (descriptor,) = seats.take_message(guest.connection, patience(10), seats._belonging_to_offer)
    guest.listener = socket.socket(fileno=descriptor)
    guest.say({"taken": message["seat"]})
    wait_until(lambda: "seat-1.sock" in names_in(shared))
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as caller:
        caller.connect(str(shared / "seat-1.sock"))
        caller.sendall(b"hello\n")
        connection, _ = guest.listener.accept()
        with connection:
            connection.settimeout(0.3)
            assert connection.recv(99) == b"hello\n"
            with pytest.raises(TimeoutError):  # The caller is still there.
                connection.recv(99)
    guest.leave()


def test_a_published_seat_belongs_to_the_emulator_alone(shared, reception):
    reception()
    guest = Guest(shared)
    guest.sit()
    wait_until(lambda: "seat-1.sock" in names_in(shared))
    guest.listener.close()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as caller, pytest.raises(ConnectionRefusedError):
        caller.connect(str(shared / "seat-1.sock"))
    guest.leave()


def test_an_offer_without_an_answer_is_taken_back(shared, reception, monkeypatch):
    monkeypatch.setattr(seats, "ANSWER_SECONDS", 0.5)
    reception()
    silent = Guest(shared)
    assert silent.ask() == {"seat": 1}
    assert silent.is_sent_away()
    monkeypatch.setattr(seats, "ANSWER_SECONDS", 5)
    other = Guest(shared, "b")
    assert other.sit() == 1
    wait_until(lambda: "seat-1.sock" in names_in(shared))
    silent.leave()
    other.leave()


@pytest.mark.parametrize("answer", [{"taken": 2}, {"taken": True}, {"seat": 1}, {"taken": 1, "more": 1}])
def test_a_wrong_acknowledgement_gives_no_seat(shared, reception, answer):
    reception(2)
    guest = Guest(shared)
    assert guest.ask() == {"seat": 2}
    guest.say({"taken": 3} if answer == {"taken": 2} else answer)
    assert guest.is_sent_away()
    assert names_in(shared) == [seats.RECEPTION]
    guest.leave()


def test_whoever_speaks_after_it_has_a_seat_loses_it(shared, reception):
    reception()
    guest = Guest(shared)
    guest.sit()
    wait_until(lambda: "seat-1.sock" in names_in(shared))
    guest.say({"taken": 1})
    assert guest.is_sent_away()
    wait_until(lambda: "seat-1.sock" not in names_in(shared))
    guest.leave()


def test_two_at_once_get_two_seats_and_a_third_is_sent_away(shared, reception):
    reception(2)
    guests = [Guest(shared, host) for host in "abc"]
    assert sorted(guest.sit() for guest in guests[:2]) == [1, 2]
    assert guests[2].ask() == {"full": 2}
    assert guests[2].is_sent_away()
    for guest in guests:
        guest.leave()


def test_500_without_a_seat_keep_nobody_out(shared, reception):
    reception()
    first = Guest(shared)
    first.sit()
    for number in range(500):
        surplus = Guest(shared, f"surplus-{number}")
        assert surplus.ask() == {"full": 1}
        surplus.leave()
    first.leave()
    again = Guest(shared)
    assert again.sit() == 1
    again.leave()


def test_wrong_guests_hold_up_nobody_and_are_sent_away(shared, reception, monkeypatch):
    monkeypatch.setattr(seats, "ANSWER_SECONDS", 3)
    reception(2)
    lines = (b"", b"{", b"x" * 5000, b"{}\n", encode({"schema": SCHEMA, "seat": True, "host": "a/b"}), b"\xff\n",
             encode({"schema": SCHEMA, "seat": True, "host": "x" * 65}), encode({"schema": SCHEMA, "seat": True}))
    with nothing_left_open():
        wrong = [Guest(shared) for _ in lines]
        for guest, line in zip(wrong, lines, strict=True):
            guest.connection.sendall(line)
        right = Guest(shared, "b")
        started = time.monotonic()
        assert right.sit() == 2
        assert time.monotonic() - started < seats.ANSWER_SECONDS  # So long the silent ones may stay.
        assert all(guest.is_sent_away() for guest in wrong)
        right.leave()
        for guest in wrong:
            guest.connection.close()
        wait_until(lambda: names_in(shared) == [seats.RECEPTION])


def test_a_guest_who_sends_descriptors_is_sent_away_and_leaves_none_behind(shared, reception):
    reception()
    with nothing_left_open():
        guest = Guest(shared)
        with open(os.devnull) as sent:
            socket.send_fds(guest.connection, [encode({"schema": SCHEMA, "seat": True, "host": "a"})], [sent.fileno()] * 5)
        assert guest.is_sent_away()
        guest.connection.close()


def test_a_new_reception_removes_what_the_last_one_left(shared, reception):
    for name in ("seat-3.sock", ".seat-2.9", seats.RECEPTION):
        left = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        left.bind(str(shared / name))
        left.close()
    reception()
    assert names_in(shared) == [seats.RECEPTION]


def test_a_closed_reception_leaves_nothing_and_ends_every_claim(shared, reception):
    opened = reception(2)
    guests = [Guest(shared, host) for host in "ab"]
    guests[0].sit()
    guests[1].ask()
    opened.close()
    assert names_in(shared) == []
    assert all(guest.is_sent_away() for guest in guests)
    for guest in guests:
        guest.leave()


def test_a_reception_that_cannot_open_can_be_opened_later(short):
    late = seats.Reception(short / "none", 1)
    with pytest.raises(FileNotFoundError):
        late.open()
    late.close()


# --- a line and its descriptors ----------------------------------------------------------------------

@pytest.fixture
def pair():
    ends = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    yield ends
    for end in ends:
        end.close()


def belongs(count):
    return lambda _message: count


def test_a_line_that_comes_byte_by_byte_keeps_its_descriptors(pair, tmp_path):
    line = encode({"files": ["x"]})
    with (tmp_path / "x").open("wb") as sent:
        socket.send_fds(pair[0], [line[:1]], [sent.fileno()])

    def drip():
        for at in range(1, len(line)):
            pair[0].sendall(line[at:at + 1])
            time.sleep(0.001)

    dripping = threading.Thread(target=drip)
    dripping.start()
    message, descriptors = seats.take_message(pair[1], patience(5), belongs(1))
    dripping.join()
    assert message == {"files": ["x"]}
    assert not os.get_inheritable(descriptors[0])
    os.close(descriptors[0])


def test_many_small_pieces_do_not_extend_the_time(pair):
    ended = threading.Event()

    def drip():
        with suppress(OSError):
            while not ended.wait(0.05):
                pair[0].sendall(b" ")

    dripping = threading.Thread(target=drip)
    dripping.start()
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        seats.take_message(pair[1], patience(0.5), belongs(0))
    ended.set()
    dripping.join()
    assert time.monotonic() - started < 5


@pytest.mark.parametrize(("line", "sent", "belonging"), [
    (encode({"seat": 1}), 0, 1), (encode({"seat": 1}), 2, 1), (encode({"full": 16}), 1, 0),
    (encode({"refused": "busy"}), 1, 0), (encode({"refused": "version"}), 1, 0),
    (encode({"files": FILES}), 6, 7), (encode({"files": FILES}), 8, 7),
    pytest.param(encode({"files": FILES}), 30, 7, marks=pytest.mark.skipif(not LINUX, reason="macOS loses what it cuts off")),
    (encode({"seat": 1}) + b"x", 1, 1), (b"no line", 1, 1), (b"x" * 5000 + b"\n", 1, 1), (b"[]\n", 1, 1),
])
def test_a_wrong_number_or_a_wrong_line_closes_all_descriptors(pair, line, sent, belonging):
    with nothing_left_open():
        with open(os.devnull) as file:
            pair[0].sendmsg([line], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [file.fileno()] * sent))] if sent else [])
        pair[0].shutdown(socket.SHUT_WR)
        with pytest.raises(ProtocolError):
            seats.take_message(pair[1], patience(5), belongs(belonging))


@pytest.mark.parametrize("message", [
    {"seat": 0}, {"seat": True}, {"seat": "1"}, {"seat": 100}, {"full": 0}, {"seat": 1, "full": 1}, {}, {"files": []}])
def test_what_is_no_offer(message):
    with pytest.raises(ProtocolError):
        seats._belonging_to_offer(message)


def test_a_descriptor_beside_a_later_answer_is_an_error(shared, tmp_path):
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(shared / "x"))
    listener.listen()
    with nothing_left_open(), seats.PlainConnection(5) as connection:
        connection.connect(str(shared / "x"))
        other, _ = listener.accept()
        with open(os.devnull) as file:
            socket.send_fds(other, [encode({"accepted": True})], [file.fileno()])
        with pytest.raises(ConnectionError):
            connection.recv(4096)
        other.close()
    listener.close()


# --- the files -----------------------------------------------------------------------------------------

@pytest.fixture
def made(tmp_path):
    root = os.open(tmp_path, os.O_RDONLY)
    yield lambda names=("a", "b"): seats.make_files(root, names)
    os.close(root)


def _folder(path):
    return os.open(path, os.O_RDONLY)


def _pipe(path):
    os.mkfifo(path / "pipe")
    return os.open(path / "pipe", os.O_RDWR)


def _socket(_path):
    return socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).detach()


def _with_text(path):
    (path / "text").write_text("x")
    os.utime(path / "text", ns=(0, 0))
    return os.open(path / "text", os.O_RDWR)


def _new(path, flags):
    descriptor = os.open(path / "new", flags | os.O_CREAT, 0o600)
    os.utime(path / "new", ns=(0, 0))
    return descriptor


@pytest.mark.parametrize("wrong", [
    _folder, _pipe, _socket, _with_text, lambda path: _new(path, os.O_RDONLY), lambda path: _new(path, os.O_WRONLY),
    lambda path: os.open(path / "late", os.O_RDWR | os.O_CREAT, 0o600), lambda path: os.open(path / "a", os.O_RDWR)],
    ids=["folder", "pipe", "socket", "not empty", "read only", "write only", "already opened", "twice the same"])
def test_the_worker_takes_only_the_empty_files_of_a_run(made, tmp_path, wrong):
    with nothing_left_open():
        first, second = made()
        os.close(second)
        with pytest.raises(ProtocolError):
            seats.HandedOver(["a", "b"], [first, wrong(tmp_path)])


@pytest.mark.skipif(not LINUX, reason="tmpfs is of Linux")
def test_files_must_lie_in_a_small_tmpfs(tmp_path):
    with (tempfile.NamedTemporaryFile(dir="/dev/shm", prefix="trace-count-room-", delete=True) as shared,
          (tmp_path / "x").open("w+b") as local):
        for file in (local, shared):
            room = os.fstatvfs(file.fileno())
            if room.f_blocks * room.f_frsize > seats.MOST_ROOM or file is local:
                with pytest.raises(ProtocolError, match="small tmpfs"):
                    ROOM_CHECK(file.fileno())


def test_a_file_cannot_claim_more_than_its_folder_holds(made):
    files = seats.HandedOver(["a", "b"], made())
    os.utime(files.descriptor("a"))
    reader = files.open("a")
    os.ftruncate(files.descriptor("a"), 1 << 40)
    for use in (lambda: files.stat("a"), lambda: files.open("a"), lambda: reader.read(1)):
        with pytest.raises(ValueError, match="invalid a"):
            use()
    files.free("a", (1 << 40) - 100)
    assert files.stat("a").st_size == 1 << 40
    files.close()


def test_a_reader_gives_no_byte_beyond_the_length_that_was_checked(made, monkeypatch):
    """The file grows between the look at its length and the reading."""
    files = seats.HandedOver(["a", "b"], made())
    files.write("a", b"0123", patience(5))
    reader, look, late = files.open("a"), os.fstat, [b"4567", b"89"]

    def grows_after(descriptor):
        info = look(descriptor)
        if late:
            os.pwrite(descriptor, late.pop(0), info.st_size)
        return info

    monkeypatch.setattr(seats.os, "fstat", grows_after)
    assert [reader.read(100) for _ in range(4)] == [b"0123", b"4567", b"89", b""]
    files.close()


def test_a_reader_has_a_position_of_its_own_and_survives_a_cut(made):
    files = seats.HandedOver(["a", "b"], made())
    files.write("a", b"0123456789", patience(5))
    first, second = files.open("a"), files.open("a")
    assert first.read(4) == b"0123"
    assert second.read(2) == b"01"
    second.seek(8)
    assert second.read() == b"89"
    os.ftruncate(files.descriptor("a"), 5)
    assert first.read(100) == b"4"
    assert first.read(100) == b""
    first.close()
    assert files.open("a").read() == b"01234"
    files.close()


def test_an_output_is_there_once_it_was_opened(made, tmp_path):
    files = seats.HandedOver(["a", "b"], made())
    assert files.stat("a") is None
    with pytest.raises(FileNotFoundError):
        files.open("a")
    (tmp_path / "a").open("w").close()
    assert files.stat("a").st_size == 0
    assert files.open("a").read() == b""
    files.close()


def test_a_write_that_gets_nowhere_ends_with_the_time(made, monkeypatch):
    files = seats.HandedOver(["a", "b"], made())
    monkeypatch.setattr(seats.os, "pwrite", lambda *_args: 0)
    with pytest.raises(TimeoutError):
        files.write("a", b"data", patience(0.2))
    files.close()


def test_a_write_in_pieces_arrives_whole_and_looks_between_them(made, monkeypatch):
    monkeypatch.setattr(seats, "LOOK_SECONDS", 0)
    files, looks, write = seats.HandedOver(["a", "b"], made()), [], os.pwrite
    monkeypatch.setattr(seats.os, "pwrite", lambda descriptor, data, at: write(descriptor, data[:300_000], at))
    data = os.urandom(3_000_000)
    files.write("a", data, patience(10, lambda: looks.append(1)))
    assert files.open("a").read(len(data) + 1) == data
    assert len(looks) >= 10
    files.close()


# --- runs ----------------------------------------------------------------------------------------------

class Allows:
    directory, memory_bytes = Path(), 0

    def __init__(self, ends_after=float("inf")):
        self.told, self.ends_at = [], time.monotonic() + ends_after

    def tick(self, _reached, can_pause):
        if time.monotonic() > self.ends_at:
            raise Ended("STOPPED")
        return True

    def launched(self):
        self.told.append("launched")

    def accepted(self, _engine):
        self.told.append("accepted")

    def stands_still(self):
        self.told.append("stands still")

    def emulator_ended(self):
        self.told.append("ended")


def execute(backend, shared, pump=list, image=b"image", end_ns=100, **options):
    """Run once. Returns the outputs after the run, as the runner reads them."""
    with backend.stage(RUN, None) as stage:
        for name in execution.INPUTS:
            stage.create(name, image)
        backend.execute(RUN, stage, end_ns, pump, **options)
        return {name: read(stage, name) for name in execution.OUTPUTS}


def read(stage, name):
    with stage.open(name) as source:
        return source.read()


def test_evidence_and_a_users_run_over_a_seat(shared, reception, emulator):
    reception()
    for options in ({}, {"allowance": Allows()}):
        process = emulator()
        with nothing_left_open():
            outputs = execute(backend_for(shared, process), shared, **options)
        assert outputs == {"tap.txt": b"trace-tap 1\n", "lab.events": b"trace-lab 1\n", "uart.log": b"trace-lab 1\n"}
        assert process.wait(timeout=10) == 0


@pytest.mark.parametrize("user", [True, False])
def test_c6_seat_negotiates_and_runs_only_the_verified_binary(shared, reception, emulator, tmp_path, monkeypatch, user):
    reception()
    c6 = tmp_path / "bin/qemu-system-riscv32"
    c6.parent.mkdir()
    pid = tmp_path / "c6-pid"
    c6.write_text(STUB.format(python=sys.executable, mode="complete", pidfile=str(pid)))
    c6.chmod(0o755)
    c6.with_suffix(".sha256").write_text(emulator_service.digest_file(c6) + "\n")
    rom = tmp_path / "share/qemu/esp32c6_rev0_rom.elf"
    rom.parent.mkdir(parents=True, exist_ok=True)
    rom.write_bytes(b"test ROM")
    digest = emulator_service.digest_file(rom)
    monkeypatch.setattr(emulator_service, "C6_ROM_SHA256", digest)
    process = emulator("fail", binary=c6.with_name("qemu-system-xtensa"), prepare=f"emulator_service.C6_ROM_SHA256 = {digest!r}")
    backend = backend_for(shared, process)
    assert backend.ready(profile="qemu-esp32c6")
    with nothing_left_open():
        outputs = execute(backend, shared, profile="qemu-esp32c6", allowance=Allows() if user else None)
    assert outputs["tap.txt"] == b"trace-tap 1\n"
    args = json.loads(pid.with_suffix(".args").read_text())
    assert args[args.index("-bios") + 1] == str(rom)
    assert args[args.index("-machine") + 1] == "esp32c6,trace-end-ns=100"
    assert not emulator.pidfile.exists()
    assert process.wait(timeout=10) == 0


def test_the_inputs_arrive_and_the_outputs_and_the_clock_can_be_followed(shared, reception, emulator):
    reception()
    process = emulator("steps-in-place")
    backend, image, shown = backend_for(shared, process), os.urandom(5_000_000), []
    allowance = Allows()
    with backend.stage(RUN, None) as stage:
        for name in execution.INPUTS:
            stage.create(name, image)

        def pump():
            run = process.files / RUN / "flash.bin"
            if not shown and run.exists():
                assert run.read_bytes() == image
            info = stage.stat("uart.log")
            shown.append((stage.clock() or 0, info.st_size if info else 0))
            if info:
                stage.forget("uart.log", info.st_size)
            return []

        backend.execute(RUN, stage, 1000, pump, allowance=allowance)
        assert stage.clock() == 1000
        assert stage.stat("uart.log").st_size == len("trace-lab 1\n") + 100
    assert shown == sorted(shown) and len({clock for clock, _ in shown}) > 5
    assert allowance.told == ["accepted", "ended"]


@pytest.mark.parametrize("missing", execution.OUTPUTS)
@pytest.mark.parametrize("is_users", [False, True])
def test_a_run_whose_output_was_never_opened_is_not_complete(shared, reception, emulator, missing, is_users):
    reception()
    backend = backend_for(shared, emulator("without-" + missing))
    with pytest.raises(ValueError, match="did not complete"):
        execute(backend, shared, **({"allowance": Allows()} if is_users else {}))


@pytest.mark.parametrize("is_users", [False, True])
def test_an_output_that_was_opened_and_stays_empty_is_complete(shared, reception, emulator, is_users):
    reception()
    backend = backend_for(shared, emulator("quiet"))
    assert execute(backend, shared, **({"allowance": Allows()} if is_users else {}))["uart.log"] == b""


def test_a_stop_before_the_outputs_is_the_error_of_before(shared, reception, emulator):
    reception()
    backend = backend_for(shared, emulator("without-tap.txt"))
    with pytest.raises(ValueError, match="missing QEMU output|did not complete"):
        execute(backend, shared, pump=lambda: execution.STOP)


def test_busy_before_the_files_and_then_a_complete_run(shared, reception, emulator, monkeypatch):
    """The first answer is a refusal without files, the second a run."""
    reception()
    process = emulator()
    backend, answers, hand_over = backend_for(shared, process), [], seats.hand_over

    def refused_once(connection, names, inputs, waiting):
        if not answers:
            connection.shutdown(socket.SHUT_RDWR)
            with contextmanager(_somebody_who_says)({"refused": "busy"}) as other:
                answers.append(hand_over(other, names, inputs, waiting))
            return answers[-1]
        answers.append(hand_over(connection, names, inputs, waiting))
        return answers[-1]

    monkeypatch.setattr(seats, "hand_over", refused_once)
    with nothing_left_open():
        assert execute(backend, shared)["tap.txt"] == b"trace-tap 1\n"
    assert answers[0] == {"refused": "busy"} and len(answers) == 2


def _somebody_who_says(message):
    here, there = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    there.sendall(encode(message))
    try:
        yield here
    finally:
        here.close()
        there.close()


def test_a_stop_is_heard_while_an_emulator_does_not_react(shared, reception, emulator):
    reception()
    process = emulator()
    backend = backend_for(shared, process)
    process.send_signal(signal.SIGSTOP)
    threading.Timer(3, lambda: process.send_signal(signal.SIGCONT)).start()
    started = time.monotonic()
    ended = []

    class StopsSoon(Allows):
        def tick(self, _reached, can_pause):
            if time.monotonic() - started > 0.5:
                ended.append(time.monotonic() - started)
                raise Ended("STOPPED")
            return True

    with nothing_left_open(), pytest.raises(Ended, match="STOPPED"):
        execute(backend, shared, allowance=StopsSoon())
    assert ended[0] < 3  # It does not react before.
    assert not backend.is_unconfirmed()
    assert not emulator.pidfile.exists()


def test_evidence_gives_up_on_an_emulator_that_does_not_react(shared, reception, emulator, monkeypatch):
    monkeypatch.setattr(execution, "_CONNECT_SECONDS", 0.5)
    monkeypatch.setattr(execution, "_DRAIN_SECONDS", 0.5)
    reception()
    process = emulator()
    backend = backend_for(shared, process)
    process.send_signal(signal.SIGSTOP)
    started = time.monotonic()
    with nothing_left_open(), pytest.raises(ValueError, match="execution failed"):
        execute(backend, shared)
    assert time.monotonic() - started < 10
    assert backend.is_unconfirmed()


def request(run=RUN):
    return encode({"schema": SCHEMA, "run": run, "emulator": emulator_service.EMULATOR, "chip": emulator_service.CHIP,
                   "params": {"end_ns": 100}})


def test_40_broken_hand_overs_leave_nothing(shared, reception, emulator):
    reception()
    process = emulator()
    backend = backend_for(shared, process)
    image = bytes(3_000_000)
    with nothing_left_open():
        for number in range(40):
            with backend._connect(5) as connection:
                connection.sendall(request(f"{number:032x}"))
                if number % 4:
                    message, descriptors = seats.take_message(connection, patience(5), belongs(7))
                    files = seats.HandedOver(message["files"], descriptors)
                    files.write("flash.bin", image[:number % 4 * 1_000_000], patience(5))
                    files.close()
    wait_until(backend.idle)
    assert os.listdir(process.files) == [seats.SEAT_FILE]
    assert execute(backend, shared)["tap.txt"] == b"trace-tap 1\n"


def test_an_emulator_that_ends_during_the_hand_over(shared, reception, emulator):
    reception()
    process = emulator()
    backend = backend_for(shared, process)
    process.send_signal(signal.SIGSTOP)
    threading.Timer(0.3, process.kill).start()
    with nothing_left_open(), pytest.raises(ValueError, match="invalid|closed|execution failed"):
        execute(backend, shared)
    wait_until(lambda: names_in(shared) == [seats.RECEPTION])


def test_no_result_without_a_confirmed_end(shared, reception, emulator, monkeypatch):
    reception()
    backend = backend_for(shared, emulator())
    monkeypatch.setattr(execution, "_drain", lambda *_args: False)
    with pytest.raises(ValueError, match="cleanup not confirmed"):
        execute(backend, shared)
    assert backend.is_unconfirmed()


def test_the_files_can_be_read_after_the_emulator_has_gone(shared, reception, emulator):
    reception()
    process = emulator()
    backend = backend_for(shared, process)
    with backend.stage(RUN, None) as stage:
        for name in execution.INPUTS:
            stage.create(name, b"x")
        backend.execute(RUN, stage, 100, list)
        process.wait(timeout=10)
        shutil.rmtree(process.files)
        stage.forget("tap.txt", 4)
        assert read(stage, "lab.events") == b"trace-lab 1\n"


def test_a_child_that_cannot_be_confined_runs_nothing(shared, reception, emulator):
    reception()
    process = emulator(prepare=NO_FILTER_LATER)
    with pytest.raises(ValueError, match="refused"):
        execute(backend_for(shared, process), shared)
    assert not emulator.pidfile.exists()
    assert os.listdir(process.files) == [seats.SEAT_FILE]


def test_without_a_filter_no_emulator_asks_for_a_seat(shared, reception, emulator):
    reception()
    process = emulator(prepare="confine.is_possible = lambda: False")
    assert process.wait(timeout=10) == 1
    assert "on an ARM computer, build Trace there. See docs/hosting.md." in process.stderr.read().decode()
    assert names_in(shared) == [seats.RECEPTION]


def test_without_a_filter_an_emulated_image_waits_without_a_seat(shared, reception, emulator, tmp_path, monkeypatch):
    reception()
    machine = tmp_path / "arch"
    machine.write_text("another\n")
    process = emulator(prepare="from pathlib import Path; from tracecad.firmware import emulator_health\n"
                               f"emulator_health.KERNEL_MACHINE = Path({str(machine)!r}); confine.is_possible = lambda: False")
    said = process.stderr.readline().decode()
    assert "waits without work" in said
    assert "ends with code" not in said
    assert "on an ARM computer, build Trace there. See docs/hosting.md." in said
    with pytest.raises(subprocess.TimeoutExpired):
        process.wait(timeout=1)
    assert names_in(shared) == [seats.RECEPTION]
    assert os.listdir(process.files) == []
    monkeypatch.setattr(emulator_health, "KERNEL_MACHINE", machine)
    monkeypatch.setattr(emulator_health, "is_closed", lambda: True)
    monkeypatch.setenv("TRACE_EMULATOR_FILES", str(process.files))
    emulator_health.main()
    process.send_signal(signal.SIGTERM)
    assert process.wait(timeout=5) == 0
    assert process.stderr.read() == b""


# --- health, and other emulators ---------------------------------------------------------------------------

def test_health_idle_and_during_a_run(shared, reception, emulator):
    reception()
    process = emulator("hang")
    backend = backend_for(shared, process)
    wait_until(lambda: is_healthy(shared, process))
    ends = threading.Event()
    running = threading.Thread(target=lambda: _until(ends, backend, shared))
    running.start()
    try:
        wait_for_pid(emulator)
        wait_until(lambda: is_healthy(shared, process))
    finally:
        ends.set()
        running.join(timeout=20)
    assert not running.is_alive()


def _until(ends, backend, shared):
    execute(backend, shared, pump=lambda: execution.STOP if ends.is_set() else [])


def test_health_needs_a_seat_that_is_its_own(shared, reception, emulator):
    """The reception is new. The old owner of the seat does not react, and another emulator has its number."""
    first = reception()
    old = emulator(host="old")
    backend_for(shared, old)
    old.send_signal(signal.SIGSTOP)
    first.close()
    reception()
    new = emulator(host="new")
    wait_until(lambda: is_healthy(shared, new))
    assert (old.files / seats.SEAT_FILE).read_text()[:2] == (new.files / seats.SEAT_FILE).read_text()[:2] == "1 "
    assert not is_healthy(shared, old)
    new.send_signal(signal.SIGSTOP)
    assert not is_healthy(shared, new)


def test_one_emulator_too_many_waits_says_so_once_and_steps_in(shared, reception, emulator):
    reception()
    first = emulator()
    backend_for(shared, first)
    second = emulator(host="b")
    assert b"The only place is taken. This emulator waits." in second.stderr.readline()
    time.sleep(1)  # It asks five times a second here.
    assert not is_healthy(shared, second)
    first.kill()
    wait_until(lambda: is_healthy(shared, second))
    second.kill()
    assert b"taken" not in second.stderr.read()


def test_only_an_unexpected_answer_at_the_reception_is_logged_and_not_every_time(shared, monkeypatch, caplog):
    """Nobody listens at first, which is normal. Then somebody sends a wrong line again and again."""
    monkeypatch.setattr(seats, "SEARCH_SECONDS", 0.01)
    tries = []

    class Enough(Exception):
        pass

    def ask(*_args):
        tries.append(1)
        if len(tries) == 30:
            raise Enough
        raise (FileNotFoundError if len(tries) < 10 else ConnectionRefusedError if len(tries) < 20 else ProtocolError)("wrong line")

    monkeypatch.setattr(seats, "_ask", ask)
    with pytest.raises(Enough):
        seats.claim(shared, shared, NAME)
    assert caplog.messages == ["This emulator has no place yet and tries again: ProtocolError: wrong line"]


def test_an_idle_emulator_asks_the_next_reception(shared, reception, emulator):
    opened = reception()
    process = emulator()
    backend = backend_for(shared, process)
    opened.close()
    wait_until(lambda: os.listdir(process.files) == [])
    assert not is_healthy(shared, process)
    reception()
    wait_until(lambda: is_healthy(shared, process))
    assert execute(backend, shared)["tap.txt"] == b"trace-tap 1\n"


@pytest.mark.parametrize(("before", "after", "seated"), [(7, 2, [1, 2]), (2, 7, [6, 7]), (7, 7, [5, 6, 7])])
def test_emulators_that_stay_meet_a_worker_with_another_number(shared, reception, emulator, before, after, seated):
    """Compose replaces the worker when the number changes, and keeps the emulators that are left."""
    first = reception(before)
    processes = [emulator(host=host) for host in "abc"[:max(2, len(seated))] + ("c" if after < before else "")]
    wait_until(lambda: sum(is_healthy(shared, process) for process in processes) == min(before, len(processes)))
    first.close()
    reception(after)
    wait_until(lambda: names_in(shared) == [seats.RECEPTION, *(f"seat-{number}.sock" for number in seated)])
    wait_until(lambda: sum(is_healthy(shared, process) for process in processes) == len(seated))
    backend = backend_for(shared, processes[0], seated[0])
    assert execute(backend, shared)["tap.txt"] == b"trace-tap 1\n"


def test_a_caller_who_has_gone_ends_neither_the_service_nor_a_run(shared, reception, emulator, tmp_path):
    """macOS says so when the call is accepted. Here every call is one as long as the file `gone` exists."""
    gone, refused = tmp_path / "gone", tmp_path / "refused"
    reception()
    process = emulator("steps-in-place", prepare=f"""
import os
accept = socket.socket.accept
def accept_unless_gone(listener):
    connection = accept(listener)
    if os.path.exists({str(gone)!r}):
        with open({str(refused)!r}, "a") as said:
            said.write("x")
        connection[0].close()
        raise ConnectionAbortedError
    return connection
socket.socket.accept = accept_unless_gone""")
    backend = backend_for(shared, process)
    gone.touch()
    wait_until(lambda: not backend.idle() and refused.exists())
    gone.unlink()
    wait_until(backend.idle)

    def pump():
        gone.touch()  # The run has been accepted by now.
        with suppress(OSError):
            backend._connect(1).close()
        return []

    assert execute(backend, shared, pump, end_ns=1000, allowance=Allows())["tap.txt"] == b"trace-tap 1\n"
    assert len(refused.read_text()) > 5


# --- impedance ----------------------------------------------------------------------------------------------

@pytest.fixture
def solver(tmp_path, monkeypatch, emulator, shared):
    """An emulator with a stand-in for kisi, and the client that asks it."""
    directory = tmp_path / "solver"
    directory.mkdir()
    stub = Stub(directory)
    monkeypatch.setattr(kisi, "SHA256", stub.digest)
    monkeypatch.setattr(execution, "_BUSY_RETRY_SECONDS", 0.05)

    def start(mode="complete", sha256=stub.digest, prepare=""):
        process = emulator("complete", "a", stub.node(mode), sha256, TRACE_KISI=str(stub.program),
                           prepare="kisi.NODE, kisi.SHA256 = arguments\n" + prepare)
        monkeypatch.setattr(emulator_service, "BINARY", str(process.binary))
        backend_for(shared, process)
        return execution.SeatKisi(place(shared), shared.parent / "store")

    start.log = stub.log
    return start


def test_impedance_over_a_seat(shared, reception, solver):
    reception()
    client = solver()
    with nothing_left_open():
        ended, data = client.run(kisi.QUICK, KISI_INPUTS, 10)
    assert ended == "complete"
    assert [entry["name"] for entry in kisi.read_results(data)] == ["pieces", "net"]


def test_impedance_with_another_version_is_refused_without_files(shared, reception, solver):
    reception()
    client = solver(sha256="0" * 64)
    with nothing_left_open(), pytest.raises(ValueError, match="another version of kisi"):
        client.run(kisi.QUICK, KISI_INPUTS, 10)


def test_impedance_that_the_service_refuses(shared, reception, solver):
    reception()
    client = solver()
    with nothing_left_open(), pytest.raises(ValueError, match="does not accept"):
        client.run(kisi.QUICK, {**KISI_INPUTS, kisi.NAMES: b'["-x"]'}, 10)
    assert not solver.log.exists()


def test_kisi_that_cannot_be_confined_does_not_start(shared, reception, solver):
    reception()
    client = solver(prepare=NO_FILTER_LATER)
    ended, data = client.run(kisi.QUICK, KISI_INPUTS, 10)
    assert (ended, data) == ("unavailable", b"")
    assert not solver.log.exists()
    with pytest.raises(ValueError, match="kisi did not start"):
        impedance._check_run(ended, kisi.read_results(data))


def test_impedance_that_ends_without_results(shared, reception, solver):
    reception()
    client = solver()
    os.unlink(Path(solver.log.parent) / "node-complete")
    ended, data = client.run(kisi.QUICK, KISI_INPUTS, 10)
    assert (ended, data) == ("exited", b"")


def test_impedance_without_a_confirmed_end_gives_no_result(shared, reception, solver, monkeypatch):
    reception()
    client = solver()
    monkeypatch.setattr(execution, "_drain", lambda *_args: False)
    with nothing_left_open(), pytest.raises(execution.Stopped):
        client.run(kisi.QUICK, KISI_INPUTS, 1)
    assert client._service.is_unconfirmed()


def test_health_during_impedance(shared, reception, solver):
    reception()
    client = solver("slow")
    answers = []
    calculating = threading.Thread(target=lambda: answers.append(client.run(kisi.QUICK, KISI_INPUTS, 10)))
    calculating.start()
    wait_until(solver.log.exists)
    files, = [path for path in shared.parent.glob("own-*")]
    emulator_health.check(shared, files)
    calculating.join(timeout=20)
    assert answers[0][0] == "complete"


def test_a_calculation_outlives_its_reception_and_keeps_its_seat(shared, reception, solver, emulator):
    """The next worker gives the seat to another emulator, which nobody uses before the calculation has ended."""
    first = reception()
    client, answers = solver("slow"), []
    other = emulator(host="b")
    assert b"taken" in other.stderr.readline()  # It has started, which takes longer than the calculation on some machines.
    calculating = threading.Thread(target=lambda: answers.append(client.run(kisi.QUICK, KISI_INPUTS, 10)))
    calculating.start()
    wait_until(solver.log.exists)
    first.close()
    reception()
    wait_until(lambda: is_healthy(shared, other))
    assert client._service.try_turn() is None
    calculating.join(timeout=20)
    assert answers[0][0] == "complete"
    turn = client._service.try_turn()
    assert turn is not None
    os.close(turn)


def test_with_no_emulators_impedance_is_switched_off_and_never_calculated_here(monkeypatch, tmp_path):
    monkeypatch.setenv("TRACE_EMULATOR_DIR", str(tmp_path))
    monkeypatch.setenv("TRACE_EMULATORS", "0")
    monkeypatch.setenv("TRACE_HOME", str(tmp_path))
    monkeypatch.setattr(kisi, "run_here", lambda *_args: pytest.fail("calculated here"))
    with pytest.raises(kisi.Unavailable, match="TRACE_EMULATORS is 0"):
        impedance._run(kisi.QUICK, KISI_INPUTS)


# --- the worker ----------------------------------------------------------------------------------------------

class Lease:
    held = False

    def hold(self):
        self.held = True

    def release(self):
        self.held = False


def serving(store, shared, reception):
    places = tuple(place(shared, number) for number in (1, 2))
    backends = {each: execution.service_backend(each, Path(sys.executable), store.root) for each in places}
    return worker.Serving(store, "hosted", backends, Lease(), 8, reception)


class _Store:
    def __init__(self, root):
        self.root = root


def test_only_the_worker_with_the_store_opens_a_reception_and_closes_it_before_the_next_one(shared, tmp_path):
    store = _Store(tmp_path)
    first = serving(store, shared, seats.Reception(shared, 2))
    second = serving(store, shared, seats.Reception(shared, 2))
    first.step()
    second.step()
    assert first._reception.is_alive() and not second._reception.is_alive()
    order = []
    close, release = first._reception.close, first._store_lock.release
    first._reception.close = lambda: (time.sleep(0.5), close(), order.append("reception"))
    first._store_lock.release = lambda: (order.append("store"), release())
    closing = threading.Thread(target=first.close)
    closing.start()
    while closing.is_alive():
        second.step()
        time.sleep(0.01)
    for emulator in first.emulators.values():
        emulator.backend.close()
    second.step()
    assert order == ["reception", "store"]
    assert names_in(shared) == [seats.RECEPTION]
    second.close()
    assert names_in(shared) == []


def test_a_worker_whose_reception_has_ended_ends_too(shared, tmp_path):
    works = serving(_Store(tmp_path), shared, seats.Reception(shared, 2))
    works.step()
    works._reception.close()
    with pytest.raises(RuntimeError, match="no emulator can get a seat"):
        works.step()
    works.close()


def test_a_full_disk_for_a_moment_does_not_leave_a_worker_without_a_reception(shared, tmp_path, monkeypatch):
    works = serving(_Store(tmp_path), shared, seats.Reception(shared, 2))
    listen, failed = works._reception._listen, []

    def fails_once(*args):
        if not failed:
            failed.append(True)
            raise OSError(errno.ENOSPC, "No space left on device")
        return listen(*args)

    monkeypatch.setattr(works._reception, "_listen", fails_once)
    with pytest.raises(OSError, match="No space"):
        works.step()
    works.step()
    assert names_in(shared) == [seats.RECEPTION]
    works.close()


def test_a_killed_worker_leaves_paths_that_the_next_one_removes(shared, reception, emulator):
    code = ("import sys, time; from pathlib import Path; from tracecad.firmware.seats import Reception; "
            "r = Reception(Path(sys.argv[1]), 1); r.open(); time.sleep(600)")
    first = subprocess.Popen([sys.executable, "-c", code, str(shared)])
    process = emulator()
    wait_until(lambda: is_healthy(shared, process))
    first.kill()
    first.wait(timeout=10)
    assert "seat-1.sock" in names_in(shared)
    reception()
    wait_until(lambda: is_healthy(shared, process))
