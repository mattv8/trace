"""Health check of an emulator that has a seat: does PID 1 of this container answer on the seat that it holds?

Code that broke out of a run has the same user as this check. So `closed-python -I -S` runs it: a copy of Python that the
user can start but not read, which the kernel therefore protects, and which loads nothing that a run could have written.
In an emulated image no emulator that lacks the system call filter takes a seat. It waits without work, and that is healthy.
It stands alone, with the standard library only.
"""

import ctypes
import json
import os
import re
import socket
import sys
import time
from pathlib import Path

SCHEMA = "trace.emulator/1"
SEAT_FILE = "seat"
ANSWER_SECONDS = 2
# The machine that the kernel itself names, since Linux 6.1. `uname` names that of an emulated image instead.
KERNEL_MACHINE = Path("/proc/sys/kernel/arch")
_MAX_SEAT_BYTES = 64
_MAX_ANSWER_BYTES = 4096
_PR_GET_DUMPABLE = 3
# Nobody may look into the process, or only root. An unreadable program gets the host's fs.suid_dumpable: Ubuntu's apport and
# systemd-coredump set 2.
_CLOSED = (0, 2)
_SEAT = re.compile(rb"([1-9][0-9]?) ([0-9a-f]{32})")


class Unhealthy(Exception):
    pass


def check(shared: Path, files: Path) -> None:
    """Return when the service that wrote the seat file answers on that seat; raise Unhealthy or OSError otherwise."""
    seat, name = _read_seat(files / SEAT_FILE)
    answer = _ask(shared / f"seat-{seat}.sock", name)
    if answer.get("own") is not True:
        raise Unhealthy(f"another emulator answers on seat {seat}")
    if answer.get("ready") is not True or type(answer.get("supports")) is not list or not answer["supports"]:
        raise Unhealthy("the service is not ready")


def _read_seat(path: Path) -> tuple[int, str]:
    # A run may have put anything in place of the file. Neither a link nor a pipe may hold up the check.
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        found = _SEAT.fullmatch(os.read(descriptor, _MAX_SEAT_BYTES))
    finally:
        os.close(descriptor)
    if not found:
        raise Unhealthy("the seat file is damaged")
    return int(found[1]), found[2].decode("ascii")


def _ask(path: Path, name: str) -> dict:
    deadline = time.monotonic() + ANSWER_SECONDS
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(ANSWER_SECONDS)
        connection.connect(str(path))
        connection.sendall(json.dumps({"schema": SCHEMA, "health": name}).encode("ascii") + b"\n")
        line = _read_line(connection, deadline)
    try:
        answer = json.loads(line)
    except ValueError:
        answer = None
    if type(answer) is not dict:
        raise Unhealthy("the answer is not valid")
    return answer


def _read_line(connection: socket.socket, deadline: float) -> bytes:
    data = b""
    while not data.endswith(b"\n"):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("no complete answer in time")
        connection.settimeout(remaining)
        chunk = connection.recv(_MAX_ANSWER_BYTES)
        data += chunk
        if not chunk or len(data) > _MAX_ANSWER_BYTES:
            raise Unhealthy("the answer is not complete")
    return data


def is_emulated() -> bool:
    """Whether this image is built for another processor than the computer has. A kernel that does not say so counts as no."""
    try:
        machine = KERNEL_MACHINE.read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return False
    return machine not in ("", os.uname().machine)  # A masked file is empty.


def _has_no_seat(files: Path) -> bool:
    """Whether nothing at all is in the place of the seat file. A folder that cannot be read is an OSError."""
    return SEAT_FILE not in os.listdir(files)


def is_closed() -> bool:
    """Whether the kernel keeps other processes of this user out of this one. Only Linux can say so."""
    return sys.platform == "linux" and ctypes.CDLL(None).prctl(_PR_GET_DUMPABLE, 0, 0, 0, 0) in _CLOSED


def main() -> None:
    if not is_closed():
        sys.exit("unhealthy: other processes could take over this check")
    try:
        # Emulation has no system call filter, and without one no emulator takes a seat. The missing file alone does not show
        # that there never was a run: one that broke out can delete it.
        if is_emulated() and _has_no_seat(Path(os.environ["TRACE_EMULATOR_FILES"])):
            print("healthy: the emulator waits without work, because the image is built for another kind of processor")
            return
        check(Path(os.environ["TRACE_EMULATOR_DIR"]), Path(os.environ["TRACE_EMULATOR_FILES"]))
    except (OSError, KeyError, Unhealthy) as error:
        sys.exit(f"unhealthy: {error}")


if __name__ == "__main__":
    main()
