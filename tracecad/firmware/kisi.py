"""Bounded runs of kisi, a separate GPL-3.0 program (https://github.com/riehlies/kisi), over files staged in a folder.

The emulator service and native development start the same commands with the same limits from here. It needs only the
standard library.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

VERSION = "0.3.5"
SHA256 = "eec369045c5183a123e2d51a86444e43376b8059c1483b1f0d7b247affea97cd"
PROGRAM = "/opt/kisi/kisi.mjs"
NODE = "node"

QUICK, PRECISE = "quick", "precise"
MODES = (QUICK, PRECISE)
# Boards in the folder: one with every trace cut into short pieces, one with the nets as they are.
PIECES, NETS = "pieces.kicad_pcb", "nets.kicad_pcb"
CLASSES = ("pieces.kicad_pro", "nets.kicad_pro")
STACK, NAMES, RESULTS = "stack.json", "names.json", "results.jsonl"
INPUTS = (PIECES, NETS, *CLASSES, STACK, NAMES)

MAX_BOARD_BYTES = 12 * 1024 * 1024
MAX_NAMES_BYTES = 256 * 1024
MAX_NETS = 400
MAX_NAME = 256

_POLL_SECONDS = 0.05
_KILL_SECONDS = 10
_MIB = 1024 * 1024
# The field solver starts one thread less than the processors it sees. One solver thread stays within the memory limit
# (313 MiB for a pair in the container; two threads needed 431 MiB), whatever the machine has.
_TWO_PROCESSORS = ("data:text/javascript,import os from 'node:os'; import { syncBuiltinESMExports } from 'node:module';"
                   "os.availableParallelism = () => 2; syncBuiltinESMExports();")
# Without these, V8 takes more the more memory the machine has: 560 MiB for that pair on a Mac, and 451 MiB with them.
_HEAP = ("--max-old-space-size=192", "--max-semi-space-size=4")
# Seconds the field solver may start new cross-sections: for the pieces, then for the net.
_PIECES_SOLVER_SECONDS, _NET_SOLVER_SECONDS = 25, 65


class Unavailable(ValueError):
    """kisi cannot run here. The text is one sentence for people."""


@dataclass(frozen=True)
class Limits:
    """What one request may use, over all its commands."""

    seconds: float = 120.0
    memory_bytes: int = 480 * _MIB
    output_bytes: int = 6 * _MIB
    results_bytes: int = 15 * _MIB


@dataclass(frozen=True)
class Command:
    """One start of kisi. `name` says what its result is; `net` is the net it asks about."""

    name: str
    arguments: tuple[str, ...]
    net: str | None = None


def program() -> Path:
    return Path(os.environ.get("TRACE_KISI") or PROGRAM)


def digest(path: Path) -> str | None:
    """SHA-256 of the installed program, or None when there is none."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def check_program(path: Path) -> None:
    found = digest(path)
    if found is None:
        raise Unavailable(f"kisi is not installed: put kisi.mjs {VERSION} from https://github.com/riehlies/kisi/releases "
                          "on this computer and set TRACE_KISI to its path")
    if found != SHA256:
        raise Unavailable(f"The installed kisi is not the released version {VERSION}")


def read_names(data: bytes) -> tuple[str, ...]:
    """The nets of a request, strictly: kisi must never read one as an option."""
    try:
        names = json.loads(data)
    except (ValueError, RecursionError):
        raise ValueError("invalid net names") from None
    if (type(names) is not list or len(names) > MAX_NETS
            or any(type(name) is not str or not allowed_name(name) for name in names)):
        raise ValueError("invalid net names")
    return tuple(names)


def allowed_name(name: str) -> bool:
    return 0 < len(name) <= MAX_NAME and not name.startswith("-") and name.isprintable()


def plan(mode: str, nets: tuple[str, ...]) -> list[Command]:
    """The pieces of all traces in one command, then each net for its vias, pair and neighbours."""
    if mode not in MODES:
        raise ValueError("invalid mode")
    commands = [Command("pieces", ("overview", PIECES, "--formula"))]
    solver = ("--formula",)
    if mode == PRECISE:
        # A piece whose value changes against the formula was solved; kisi does not say which ones were.
        commands.append(Command("solved", ("overview", PIECES, "--field-time", str(_PIECES_SOLVER_SECONDS))))
        solver = ("--field-time", str(_NET_SOLVER_SECONDS // max(1, len(nets))))
    return commands + [Command("net", ("net", NETS, net, *solver), net) for net in nets]


def command_line(folder: Path, kisi: Path, command: Command) -> list[str]:
    """Node with read access to kisi and the folder only: no writing, no child processes, no other files."""
    task, board, *rest = command.arguments
    return [NODE, *_HEAP, "--permission", f"--allow-fs-read={kisi}", f"--allow-fs-read={folder}", "--allow-worker",
            "--disable-warning=SecurityWarning", "--import", _TWO_PROCESSORS, str(kisi),
            task, str(folder / board), *rest, "--no-config", "--stackup", str(folder / STACK)]


def _environment() -> dict[str, str]:
    # kisi's result cache would need a writable directory; without one it carries on.
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent", "KISI_CACHE": "/nonexistent"}


def _memory(pid: int) -> int:
    """Resident bytes of a process, or 0 when it is gone."""
    try:
        if sys.platform == "linux":
            fields = Path(f"/proc/{pid}/statm").read_text().split()
            return int(fields[1]) * os.sysconf("SC_PAGE_SIZE")
        shown = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, timeout=5, check=False)
        return int(shown.stdout or 0) * 1024
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return 0


class Run:
    """The commands of one request, one after the other, with their results written to an open file.

    Each result is a line `{"name", "net", "exit", "ended", "output"}`. `ended` is complete, exited, or the limit that
    ended the command: timeout, memory-limit or output-limit. The request goes on without a net that failed, but not
    without the pieces, and not after its time is up.
    """

    def __init__(self, folder: Path, kisi: Path, results, limits: Limits | None = None):
        self.folder, self.kisi, self.results = Path(folder), Path(kisi), results
        self.limits = limits or Limits()
        self.child = None
        self.written = 0

    def all(self, commands: list[Command], wait: Callable[[float], bool], prepare=None) -> str:
        """Run the commands. `wait` pauses for at most the given seconds and answers False when nobody needs the result."""
        deadline = time.monotonic() + self.limits.seconds
        for command in commands:
            ended = self._one(command, deadline, wait, prepare)
            if ended in ("stopped", "timeout") or (ended != "complete" and command.name == "pieces"):
                return ended
            if self.written > self.limits.results_bytes:
                return "output-limit"
        return "complete"

    def _one(self, command: Command, deadline: float, wait, prepare) -> str:
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            self.child = subprocess.Popen(
                command_line(self.folder, self.kisi, command), stdin=subprocess.DEVNULL, stdout=output, stderr=errors,
                cwd=self.folder, env=_environment(), preexec_fn=prepare,  # noqa: PLW1509 - only given by a process with one thread
            )
            try:
                ended = self._watch(output, errors, deadline, wait)
            finally:
                self.stop()
            if ended == "stopped":
                return ended
            code = self.child.returncode
            if ended is None:
                ended = "output-limit" if self._size(output, errors) > self.limits.output_bytes else (
                    "complete" if code == 0 else "exited")
            output.seek(0)
            text = output.read(self.limits.output_bytes) if ended in ("complete", "exited") else b""
            self._record(command, code, ended, text)
            return ended

    def _watch(self, output, errors, deadline: float, wait) -> str | None:
        while self.child.poll() is None:
            if time.monotonic() >= deadline:
                return "timeout"
            if self._size(output, errors) > self.limits.output_bytes:
                return "output-limit"
            if _memory(self.child.pid) > self.limits.memory_bytes:
                return "memory-limit"
            if not wait(_POLL_SECONDS):
                return "stopped"
        return None

    @staticmethod
    def _size(*files) -> int:
        return max(os.fstat(file.fileno()).st_size for file in files)

    def _record(self, command: Command, code: int | None, ended: str, output: bytes) -> None:
        line = json.dumps({"name": command.name, "net": command.net, "exit": code, "ended": ended,
                           "output": output.decode("utf-8", "replace")}).encode("ascii") + b"\n"
        self.written += len(line)
        if self.written <= self.limits.results_bytes:
            self.results.write(line)
            self.results.flush()

    def stop(self) -> None:
        if self.child is not None and self.child.poll() is None:
            self.child.kill()
            self.child.wait(timeout=_KILL_SECONDS)


def run_here(folder: Path, mode: str, nets: tuple[str, ...], limits: Limits | None = None) -> str:
    """Run a request as child processes of this one, for development without the emulator service."""
    kisi = program().resolve()
    check_program(kisi)
    folder = Path(folder).resolve()

    def wait(seconds: float) -> bool:
        time.sleep(seconds)
        return True

    with open(folder / RESULTS, "xb") as results:
        try:
            return Run(folder, kisi, results, limits).all(plan(mode, nets), wait)
        except FileNotFoundError:
            raise Unavailable("kisi needs Node.js 22.13 or newer, and there is no node on this computer") from None


def read_results(data: bytes) -> list[dict]:
    """The lines of a results file, checked. Anything else raises ValueError."""
    results = []
    for line in data.splitlines():
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            raise ValueError("invalid kisi results") from None
        if (type(entry) is not dict or set(entry) != {"name", "net", "exit", "ended", "output"}
                or type(entry["output"]) is not str or type(entry["ended"]) is not str):
            raise ValueError("invalid kisi results")
        results.append(entry)
    return results

