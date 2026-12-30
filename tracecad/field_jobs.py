"""The worker's lanes for field calculations and board impedance, beside the queue of KiCad jobs.

A calculation runs in a child process of its own: `python -m tracecad.field_jobs` reads one request from its standard
input and writes one JSON event per line. The lane watches its memory and whether it still works, so a crash costs one
calculation. The currents come from the record that the Lab run left. Without one the child makes the run again.
"""

import contextlib
import fcntl
import hashlib
import json
import logging
import math
import os
import queue
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import IO, TYPE_CHECKING

from . import field_store, field_traces, lab_results
from .field_store import ACTIVE, FIELD_LOCK, IMPEDANCE_LOCK, Code, Reason
from .fields import Options, Room
from .jobs import Jobs
from .lab_runs import texts
from .own_code import module_command
from .sim import host
from .store import Store
from .worker import KICAD_LOCK, KicadKilled, KicadTooSlow

if TYPE_CHECKING:
    from .sim.allowance import Reached
    from .sim.record import Record

logger = logging.getLogger(__name__)


MIB = 1024 * 1024
KICAD_BYTES = 896 * MIB  # What a preview needs beside a calculation in the worker's container.
SMALL_CONTAINER_BYTES = 2560 * MIB
LEAST_BYTES = 3 * 1024 * MIB  # Without a container freed memory still counts, so the limit only stops a runaway.
BYTES_PER_THREAD = 200 * MIB  # What the solver libraries reserve but never touch.
MOST_THREADS = 8


def memory_limit() -> int:
    """Resident bytes of a calculation: what the container may use less KiCad's part, or a quarter of a whole machine."""
    memory = host.memory_bytes()
    if host.container_memory_bytes() is None:
        return max(LEAST_BYTES, memory // 4)
    return max(memory - KICAD_BYTES, memory // 2)


HANG_SECONDS = 600.0  # Without a report and without work, a calculation stands still.
IDLE_PROCESSOR_SECONDS = 1.0
GONE_SECONDS = 1.0  # For processes that were killed to disappear.
ASK_SECONDS = 1.0  # How often a calculation looks whether its time limit was raised.
LEAST_ROWS = 100_000  # A record of so many samples is used as it is.
# What the calculation holds for one sample, measured on two boards: copies of what the record holds, and the patterns.
ROW_COPIES, ROW_BYTES = 2, 3400
MAX_DATA_BYTES = 8 * 1024 * 1024
MAX_ATTEMPTS = 2
MAX_IMPEDANCE_BYTES = 4 * 1024 * 1024
POLL_SECONDS = 0.25
IDLE_SECONDS = 1.0
TIDY_SECONDS = 60.0
BATCH_SECONDS = 5.0  # How often an idle worker looks for batches with unfinished items.
LOCK_TRIES, LOCK_WAIT_SECONDS = 5, 0.02
EXIT_SECONDS = 5.0  # For a child that has closed its output.
# The calculation has threads of its own. Those of the libraries would come on top, and round differently for each number.
THREAD_VARIABLES = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS")
OUT_OF_MEMORY = Reason(Code.TOO_LARGE, "This board is too large for the memory available here. If mesh_mm, refine, max_seconds or "
                                       "detail fine was set, start it again without them: they can need more memory.")
KICAD_OUT_OF_MEMORY = Reason(Code.TOO_LARGE, "KiCad ran out of memory while it filled the copper areas of the board. Update "
                                             "the renders, then start the calculation again: it uses their filled board.")
KICAD_STOPPED = Reason(Code.NOT_FILLED, "KiCad was stopped from outside while it filled the copper areas of the board. Update "
                                       "the renders, then start the calculation again: it uses their filled board.")
KICAD_TOO_SLOW = Reason(Code.NOT_FILLED, "KiCad took too long to fill the copper areas of the board. Update the renders, then "
                                         "start the calculation again: it uses their filled board.")
TOO_MUCH_DATA = Reason(Code.TOO_LARGE, "This board has more copper than the 8 MiB of field data can hold.")
STOPPED_TWICE = Reason(Code.STOPPED_TWICE, "The worker stopped twice during this calculation, so it was given up. "
                                           "Start it again to retry.")
CRASHED = Reason(Code.CRASHED, "The calculation stopped with an internal error. Start it again to retry.")
STANDS_STILL = Reason(Code.TIMEOUT, f"The calculation stood still for {texts.minutes_text(HANG_SECONDS)}. Start it again to retry.")
NOT_REPRODUCED = Reason(Code.NOT_REPRODUCED, "The simulation no longer gives the stored waveform. Run the Lab again.")
AGAIN = "The simulation had to run again for the currents."


def _event(name: str, reason: Reason, **more) -> dict:
    return {"event": name, "code": reason.code, "reason": reason.text, **more}


class Refused(ValueError):
    def __init__(self, code: Code, text: str):
        super().__init__(text)
        self.reason = Reason(code, text or "This board was refused without a reason.")


class EndedEarly(Exception):
    """The Lab run that was made again did not reach its end. `ended_by` is a code of tracecad.sim.allowance.Ended."""

    def __init__(self, text: str, ended_by: str, needs_seconds: float | None):
        super().__init__(text)
        self.reason = Reason(Code.RECORDING, f"{AGAIN} {text}")
        self.ended_by = ended_by
        self.needs_seconds = needs_seconds


@contextlib.contextmanager
def _refusing(code: Code):
    """Give the refusals of one step their code."""
    try:
        yield
    except ValueError as error:
        raise Refused(code, str(error)) from error


class Superseded(Exception):
    """The request was replaced, or its result deleted, while it was calculated."""


@contextlib.contextmanager
def _exclusive(store: Store, lock_name: str):
    """Yield the lock's file descriptor, or None when another worker holds it. A child that inherits the descriptor
    keeps the lock for as long as it lives, also when this process is killed."""
    path = Path(store.root) / "locks" / lock_name
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("a") as lock:
        yield lock.fileno() if _locked(lock) else None


def _kicad_running(store: Store) -> bool:
    with _exclusive(store, KICAD_LOCK) as lock:
        return lock is None


def _locked(lock: IO) -> bool:
    """Whether this worker has the lock now. Whoever asks for a state holds it for an instant (field_store.held), which is no reason
    to give up a turn."""
    for _ in range(LOCK_TRIES):
        with contextlib.suppress(BlockingIOError):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        time.sleep(LOCK_WAIT_SECONDS)
    return False


def _resident_bytes(pid: int) -> int:
    try:
        if sys.platform == "linux":
            return int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        listing = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, check=False)
        return int(listing.stdout) * 1024
    except (OSError, ValueError, IndexError):
        return 0


def _processes() -> dict[int, tuple[int, float]]:
    """The parent and the processor seconds of every process that is alive."""
    if sys.platform != "linux":
        listing = subprocess.run(["ps", "-axo", "pid=,ppid=,time="], capture_output=True, text=True, check=False).stdout
        return {int(pid): (int(parent), _clock_seconds(used)) for pid, parent, used in map(str.split, listing.splitlines())}
    found, tick = {}, os.sysconf("SC_CLK_TCK")
    for path in Path("/proc").glob("[0-9]*/stat"):
        with contextlib.suppress(OSError):  # It ended meanwhile.
            state, parent, *rest = path.read_text().rpartition(")")[2].split()
            if state != "Z":
                found[int(path.parent.name)] = int(parent), (int(rest[9]) + int(rest[10])) / tick
    return found


def _clock_seconds(text: str) -> float:
    """What ps means with 12:03.45, or 1:12:03 for more than an hour."""
    seconds = 0.0
    for part in text.split(":"):
        seconds = 60 * seconds + float(part)
    return seconds


def _family(pid: int, processes: dict[int, tuple[int, float]]) -> set[int]:
    """This process and all that descend from it."""
    found, newest = set(), {pid} & processes.keys()
    while newest:
        found |= newest
        newest = {child for child, (parent, _) in processes.items() if parent in newest} - found
    return found


def _end_family(child: subprocess.Popen) -> None:
    """End a calculation with everything it started, also what has a process group of its own, such as the solver."""
    family = _family(child.pid, _processes()) - {child.pid}
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(child.pid, signal.SIGKILL)
    for pid in family:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGKILL)
    child.wait()
    deadline = time.monotonic() + GONE_SECONDS
    while family & _processes().keys() and time.monotonic() < deadline:
        time.sleep(0.02)


class _Work:
    """Whether a calculation still does something: it reports, or it and its children use the processor."""

    def __init__(self, pid: int):
        self._pid = pid
        self._spent: dict[int, float] = {}
        self._look_at = 0.0
        self.go_on()

    def go_on(self) -> None:
        self._since, self._used = time.monotonic(), 0.0

    def stands_still(self) -> bool:
        now = time.monotonic()
        if now < self._look_at:
            return False
        self._look_at = now + HANG_SECONDS / 60
        processes = _processes()
        spent = {pid: processes[pid][1] for pid in _family(self._pid, processes)}
        self._used += sum(max(seconds - self._spent.get(pid, 0.0), 0.0) for pid, seconds in spent.items())
        self._spent = spent
        if self._used >= IDLE_PROCESSOR_SECONDS:
            self.go_on()
        return now - self._since >= HANG_SECONDS


@dataclass
class _Course:
    """How far a request has come in this turn, over all its tries. They share the clock and the progress of the calculation,
    also with a simulation in between, which has its own."""

    state: str
    progress: float = 0.0
    _since: float = field(default_factory=time.monotonic)
    _before: tuple[float, float] = (0.0, 0.0)  # Seconds and progress of the calculation until it was interrupted.

    @property
    def seconds(self) -> float:
        """How long it has been in this state."""
        return time.monotonic() - self._since

    def enter(self, state: str) -> None:
        if state == self.state:
            return
        if self.state == "calculating":
            self._before = self.seconds, self.progress
        spent, self.progress = self._before if state == "calculating" else (0.0, 0.0)
        self.state, self._since = state, time.monotonic() - spent


class FieldLane:
    """Runs at most one field calculation of a store at a time, and none ahead of a waiting KiCad job."""

    command = tuple(module_command("tracecad.field_jobs"))

    def __init__(self, store: Store):
        self.store = store
        self.stopping = threading.Event()
        self.child: subprocess.Popen | None = None
        self._requests = field_store.open_fields(Path(store.root))
        self._tidy_at = 0.0
        self._batch_at = 0.0

    def work(self) -> None:
        while not self.stopping.is_set():
            try:
                ran = self.run_once()
            except Exception as error:  # noqa: BLE001 - fields must never stop the worker
                logger.warning("Field lane: %s", type(error).__name__)
                ran = False
            if not ran:
                self.stopping.wait(IDLE_SECONDS)

    def stop(self) -> None:
        self.stopping.set()

    def run_once(self) -> bool:
        next_item = self._next()
        pending = None
        if next_item is None and time.monotonic() >= self._batch_at:
            pending = Jobs(self.store).is_pending()
            if not pending:
                self._discover_batches()  # Batches whose items still wait find their slots, even with no open field rows.
                next_item = self._next()
        has_turn = next_item is not None and not (Jobs(self.store).is_pending() if pending is None else pending)
        memory = host.container_memory_bytes()
        if has_turn and memory is not None and memory <= SMALL_CONTAINER_BYTES and _kicad_running(self.store):
            return False
        if not has_turn and time.monotonic() < self._tidy_at:
            return False
        with _exclusive(self.store, FIELD_LOCK) as lock:
            if lock is None:
                return False
            self._remove_left_behind()
            if not has_turn or (chosen := self._next()) is None:
                return False
            self._run(*chosen, lock, waits_for_kicad=True, min_turn=self._requests.max_turn)
            self._advance_batch(chosen[0])
            return True

    def run_result(self, name: str, result: str) -> None:
        """Calculate this waiting result now, unless a worker is busy; the command line uses it without a worker."""
        memory = host.container_memory_bytes()
        if memory is not None and memory <= SMALL_CONTAINER_BYTES and _kicad_running(self.store):
            return
        with _exclusive(self.store, FIELD_LOCK) as lock:
            if lock is None:
                return
            self._remove_left_behind()
            for row in field_store.query(self.store, name, "SELECT * FROM fields WHERE result = ?", (result,)):
                if row["state"] == "waiting" or row["state"] in ACTIVE:
                    self._run(name, row, lock, waits_for_kicad=False)
                    self._advance_batch(name)

    def _advance_batch(self, name: str) -> None:
        from . import field_batch

        try:
            field_batch.advance(self.store, name)
        except (OSError, ValueError, sqlite3.Error) as error:
            logger.warning("Field batch cannot advance: project=%s error=%s", name, type(error).__name__)

    def _discover_batches(self) -> None:
        """Queue the pending batch items of every project under the field lock. It runs before the memory guard, which
        then judges the turn it may have made."""
        with _exclusive(self.store, FIELD_LOCK) as lock:
            if lock is None:
                return
            self._batch_at = time.monotonic() + BATCH_SECONDS
            from . import field_batch

            field_batch.advance_pending(self.store)

    def _remove_left_behind(self) -> None:
        """With the lock in hand no calculation is alive, so every folder that is there was left behind. The files take a look
        at every project, so they have their turn only once a minute."""
        projects = Path(self.store.root) / "projects"
        for abandoned in projects.glob("*/lab-fields/.work-*"):
            shutil.rmtree(abandoned, ignore_errors=True)
        if time.monotonic() < self._tidy_at:
            return
        for database in projects.glob("*/lab-fields/fields.sqlite3"):
            name = database.parent.parent.name
            try:
                field_store.remove_unnamed(self.store, name)
            except (OSError, ValueError, sqlite3.Error) as error:
                logger.warning("Field files of %s cannot be tidied: %s", name, type(error).__name__)
        self._tidy_at = time.monotonic() + TIDY_SECONDS

    def _next(self) -> tuple[str, dict] | None:
        return self._requests.next_request()

    def _run(self, name: str, row: dict, lock: int, *, waits_for_kicad: bool, min_turn: int | None = None) -> None:
        """`waits_for_kicad`: whether the next try comes only after the KiCad jobs. If not, each try counts."""
        # With the lock in hand, a row that says it is running was left behind by a worker that stopped.
        if row["state"] in ACTIVE and not field_store.put_back(self.store, name, row, row["attempts"]):
            return
        if row["attempts"] >= MAX_ATTEMPTS:
            self._end(name, row, "failed", STOPPED_TWICE)
            return
        row = {**row, "attempts": row["attempts"] + 1, "limit_s": None}
        try:
            begun = {"state": "calculating" if field_store.has_record(self.store, name, row["result"]) else "recording",
                     "key": field_store.fields_key(self.store, name, row), "limit_s": field_store.limit_now(self.store, name, row)}
            if not field_store.claim(self.store, name, row, min_turn=min_turn, **begun, code=None, reason=None, progress=0, started=time.time(),
                                     finished=None, attempts=row["attempts"]):
                return
            row |= begun
            self._calculate(name, row, lock, waits_for_kicad)
        except Superseded:
            logger.info("Field calculation replaced: project=%s result=%s", name, row["result"][:12])
        except Exception as error:  # noqa: BLE001 - every request must reach an end that a person can read
            logger.warning("Field calculation failed: project=%s error=%s", name, type(error).__name__)
            self._end(name, row, "failed", CRASHED)

    def _end(self, name: str, row: dict, state: str, reason: Reason, **more) -> None:
        field_store.end(self.store, name, row, state, reason, **more)
        logger.info("Field calculation ended: project=%s result=%s state=%s", name, row["result"][:12], state)

    def _calculate(self, name: str, row: dict, lock: int, waits_for_kicad: bool) -> None:
        """If the memory is not enough, it tries once more and plans with half of it: how much a mesh needs is an estimate."""
        course, most_bytes = _Course(row["state"]), memory_limit()
        for room_bytes in (most_bytes, most_bytes // 2):
            with tempfile.TemporaryDirectory(prefix=".work-", dir=field_store.folder(self.store, name), ignore_cleanup_errors=True) as folder:
                work = Path(folder)
                try:
                    request = {**self._request(name, row, work, waits_for_kicad=waits_for_kicad), "memory_bytes": most_bytes,
                               "room_bytes": room_bytes, "spent_s": course.seconds}
                except FileNotFoundError:
                    raise Superseded from None
                outcome = self._try(name, row, request, course, lock, waits_for_kicad)
                attempts = self._attempts_if_put_back(row, outcome, waits_for_kicad)
                if attempts is not None:
                    field_store.put_back(self.store, name, row, attempts)
                    return
                is_out_of_memory = course.state == "calculating" and outcome.get("reason") == OUT_OF_MEMORY.text
                if not is_out_of_memory or room_bytes < most_bytes:
                    self._settle(name, row, work, outcome)
                    return
            logger.info("Field calculation starts again with less memory: project=%s result=%s", name, row["result"][:12])

    def _attempts_if_put_back(self, row: dict, outcome: dict | None, waits_for_kicad: bool) -> int | None:
        """The attempts that count if the request has to wait for another turn. None if it has not."""
        if outcome is None or outcome.get("event") == "deferred":
            return row["attempts"] - 1
        # Killed beside a KiCad job, it or its own KiCad did not fit next to it. Alone it may, so it waits for that job.
        if outcome["event"] == "killed" and Jobs(self.store).is_pending():
            if waits_for_kicad:
                return row["attempts"] - 1
            if row["attempts"] < MAX_ATTEMPTS:
                return row["attempts"]
        return None

    def _settle(self, name: str, row: dict, work: Path, outcome: dict) -> None:
        if outcome["event"] == "done":
            self._publish(name, row, work)
            return
        state = "refused" if outcome["event"] == "refused" else "failed"
        self._end(name, row, state, Reason(Code(outcome["code"]), outcome["reason"]),
                  ended_by=outcome.get("ended_by"), needs_seconds=outcome.get("needs_seconds"))

    def _request(self, name: str, row: dict, work: Path, *, waits_for_kicad: bool = False) -> dict:
        revision, options = row["revision"], json.loads(row["options"])
        summary = lab_results.get_summary(self.store, name, row["result"])
        kept = field_store.board_path(self.store, name, revision)
        filled = kept if kept.is_file() else Jobs(self.store).filled_board(name, revision)
        lanes = min(host.cpu_lanes(), MOST_THREADS)
        if lanes == 2 and (host.container_memory_bytes() is not None
                           or (not waits_for_kicad and Jobs(self.store).is_pending())):
            lanes = 1
        return {"root": str(self.store.root), "name": name, "row": {key: row[key] for key in ("result", "token", "limit_s")},
                "result": row["result"], "revision": revision, "settings": summary["settings"], "options": options,
                "waveform_sha256": summary["waveform_sha256"], "traces_key": field_store.traces_key({**row, "record": None}), "work": str(work),
                "worker": os.getpid(), "threads": lanes,
                "source": str(self.store.source(name, revision)), "filled": str(filled) if filled else None}

    def _try(self, name: str, row: dict, request: dict, course: _Course, lock: int, waits_for_kicad: bool) -> dict | None:
        # A child that is killed cannot tidy up, so its temporary files go where the lane removes them.
        temporary = Path(request["work"]) / "tmp"
        temporary.mkdir()
        self.child = subprocess.Popen(
            self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True, pass_fds=(lock,),
            env={**os.environ, **dict.fromkeys(THREAD_VARIABLES, "1"), "TMPDIR": str(temporary)})
        try:
            return self._watch(name, row, request, course, waits_for_kicad)
        finally:
            _end_family(self.child)
            self.child.stdout.close()

    def _publish(self, name: str, row: dict, work: Path) -> None:
        if (work / "data.trcf").stat().st_size > MAX_DATA_BYTES:
            self._end(name, row, "failed", TOO_MUCH_DATA)
            return
        if field_store.publish(self.store, name, row, work, json.loads((work / "summary.json").read_text())):
            logger.info("Field calculation ready: project=%s result=%s", name, row["result"][:12])

    def _watch(self, name: str, row: dict, request: dict, course: _Course, waits_for_kicad: bool) -> dict | None:
        """Follow the child to its last event. None means that it has to wait: this worker is stopping, or a KiCad job came
        while the child fills zones. Two KiCads do not fit into the worker's memory, and the job may fill the same board."""
        child, events = self.child, queue.SimpleQueue()

        def read() -> None:
            try:
                for line in child.stdout:
                    events.put(json.loads(line))
            finally:
                events.put(None)

        with contextlib.suppress(BrokenPipeError):
            child.stdin.write(json.dumps(request).encode())
            child.stdin.close()
        threading.Thread(target=read, daemon=True).start()
        written = course.state, course.progress
        is_filling, work = False, _Work(child.pid)
        # Asked here too, so that a limit that was raised during a long step stays raised.
        clock = Clock(lambda: field_store.time_limit(self.store, name, row), row["limit_s"])
        while True:
            if self.stopping.is_set():
                return None
            clock.look()
            if work.stands_still():
                return _event("failed", STANDS_STILL)
            if _resident_bytes(child.pid) > request["memory_bytes"]:
                return _event("failed", OUT_OF_MEMORY)
            try:
                event = events.get(timeout=POLL_SECONDS)
                while event and event["event"] == "progress" and not events.empty():
                    event = events.get()  # Only the newest progress is worth a write.
            except queue.Empty:
                event = {"event": "alive"}
            if event is None:
                return self._died(name, row)
            if event["event"] != "alive":
                work.go_on()
            match event["event"]:
                case "recording" | "calculating":
                    course.enter(event["event"])
                case "traced":
                    field_store.adopt_traces(self.store, name, row, Path(request["work"]) / "traces", event["record"])
                    is_filling = request["filled"] is None
                case "filled":
                    is_filling = False
                    field_store.adopt(self.store, name, row, Path(request["work"]) / "filled.kicad_pcb",
                                      field_store.board_path(self.store, name, row["revision"]))
                case "progress":
                    course.progress = max(course.progress, event["value"])
                case "alive":
                    pass
                case _:
                    return event
            if written == (course.state, course.progress):
                wanted = field_store.is_wanted(self.store, name, row)
            else:
                anew = {} if written[0] == course.state else {"started": time.time() - course.seconds}  # Each of both has the whole time limit.
                wanted = field_store.update(self.store, name, row, state=course.state, progress=course.progress, **anew)
                written = course.state, course.progress
            if not wanted:
                raise Superseded
            if is_filling and waits_for_kicad and events.empty() and Jobs(self.store).is_pending():
                return None

    def _died(self, name: str, row: dict) -> dict | None:
        """How a child ended that says nothing more. It may still be alive, so Stop counts here as well."""
        deadline = time.monotonic() + EXIT_SECONDS
        while time.monotonic() < deadline:
            with contextlib.suppress(subprocess.TimeoutExpired):
                if self.child.wait(POLL_SECONDS) == -signal.SIGKILL:
                    return _event("killed", OUT_OF_MEMORY)
                break
            if self.stopping.is_set():
                return None
            if not field_store.is_wanted(self.store, name, row):
                raise Superseded
        return _event("failed", CRASHED)


def _kisi(board: Path, stack: dict, nets: list[str], precise: bool) -> dict:
    from . import impedance

    return impedance.calculate(board, stack, nets, precise=precise)


class ImpedanceLane:
    """Asks kisi for the impedance of boards whose fields are ready. It waits in a thread of its own, because kisi
    may have to wait for a qualification run, or for every firmware run where all share one emulator."""

    def __init__(self, store: Store, calculate: Callable[[Path, dict, list[str], bool], dict] = _kisi):
        self.store = store
        self.calculate = calculate
        self.stopping = threading.Event()
        self._requests = field_store.OpenRequests(Path(store.root), "SELECT * FROM impedance WHERE state IN ('waiting', 'calculating')")

    def work(self) -> None:
        while not self.stopping.is_set():
            try:
                ran = self.run_once()
            except Exception as error:  # noqa: BLE001 - impedance must never stop the worker
                logger.warning("Impedance lane: %s", type(error).__name__)
                ran = False
            if not ran:
                self.stopping.wait(IDLE_SECONDS)

    def stop(self) -> None:
        self.stopping.set()

    def run_once(self) -> bool:
        if self._requests.next_request() is None:
            return False
        with _exclusive(self.store, IMPEDANCE_LOCK) as lock:
            if lock is None or (chosen := self._requests.next_request()) is None:
                return False
            name, row = chosen
            self._set(name, row, state="calculating")
            self._set(name, row, **self._values(name, row), finished=time.time())
            field_store.prune(self.store, name)
            return True

    def _values(self, name: str, row: dict) -> dict:
        from .firmware.execution import Busy
        from .firmware.kisi import Unavailable

        precise = row["net"] != field_store.ALL_NETS
        try:
            design = self.store.inspect(name, row["revision"])["design"]
            board = field_store.board_path(self.store, name, row["revision"])
            if not board.is_file():
                raise ValueError("The filled board is gone. Start the field calculation again")
            nets = [row["net"]] if precise else sorted({net for part in design["components"] for net in part["pins"].values() if net})
            payload = json.dumps(self.calculate(board, json.loads(row["stack"]), nets, precise)["nets"], allow_nan=False)
            if len(payload) > MAX_IMPEDANCE_BYTES:
                raise ValueError("The impedance values of this board are too large to keep")
        except Unavailable as error:
            return {"state": "unavailable", "reason": str(error)}
        except Busy:
            return {"state": "waiting", "reason": "Firmware runs go first."}
        except ValueError as error:
            return {"state": "failed", "reason": str(error)}
        except Exception as error:  # noqa: BLE001 - every request must reach an end that a person can read
            logger.warning("Impedance failed: project=%s error=%s", name, type(error).__name__)
            return {"state": "failed", "reason": "kisi stopped with an internal error"}
        return {"state": "ready", "reason": None, "payload": payload}

    def _set(self, name: str, row: dict, **values) -> None:
        columns = ", ".join(f"{column} = ?" for column in values)
        with field_store.transaction(self.store, name) as db:
            db.execute(f"UPDATE impedance SET {columns} WHERE key = ? AND net = ?",
                       (*values.values(), row["key"], row["net"]))


@contextlib.contextmanager
def lanes(store: Store, *, field: bool = True, impedance: bool = True):
    """Run the selected lanes in threads until the caller exits."""
    running = ([FieldLane(store)] if field else []) + ([ImpedanceLane(store)] if impedance else [])
    threads = [threading.Thread(target=lane.work, daemon=True, name=type(lane).__name__) for lane in running]
    for thread in threads:
        thread.start()
    try:
        yield
    finally:
        for lane in running:
            lane.stop()
        # The field lane ends its child and puts the request back. kisi's call cannot be cut short and dies with us.
        if field:
            threads[0].join(timeout=5)


@dataclass(frozen=True)
class Engine:
    """What one calculation needs from the simulation and the field solver."""

    run: Callable
    read: Callable
    thin: Callable
    bytes_per_row: Callable
    traces: Callable
    moments: Callable
    place: Callable
    options: Callable
    calculate: Callable
    fill_zones: Callable


def _engine() -> Engine:
    from .fields import calculate
    from .sim import record, service
    from .sim.backends.recording import Plot
    from .sim.backends.thinning import Loss
    from .sim.placement import place
    from .worker import fill_zones

    def thin(plot: Path, target: Path, most_rows: int, before: Loss) -> tuple[float, int]:
        share = record.thin(plot, target, most_rows, before)
        return share, Plot.open(target).rows

    return Engine(service.run, record.read, thin, record.bytes_per_row, record.traces, record.moments, place, Options.from_json,
                  calculate, fill_zones)


def shown_share(share: float) -> float:
    """Rounded down, and below 1 until the fields are published."""
    return min(math.floor(1000 * share) / 1000, 0.999)


class Clock:
    """The time that is left of the limit, which somebody may raise at any moment."""

    def __init__(self, ask: Callable[[], float], limit: float, spent: float = 0.0):
        self._ask = ask
        self._limit = limit
        self._ask_at = 0.0
        self.restart(spent)

    def restart(self, spent: float = 0.0) -> None:
        self._started = time.monotonic() - spent

    @property
    def seconds(self) -> float:
        return time.monotonic() - self._started

    @property
    def limit(self) -> float:
        self.look()
        return self._limit

    def look(self) -> None:
        if time.monotonic() >= self._ask_at:
            self._ask_at = time.monotonic() + ASK_SECONDS
            with contextlib.suppress(OSError, sqlite3.Error):  # A busy database is asked again.
                self._limit = self._ask()

    def seconds_left(self) -> float:
        return self.limit - self.seconds


class Repetition:
    """What a Lab run may use that is made again for its currents (tracecad.sim.allowance.Allowance)."""

    def __init__(self, directory: Path, clock: Clock, emit: Callable[..., None]):
        self.directory = directory
        self.memory_bytes = host.memory_bytes() // 2  # As in the Lab, so that a run that fitted there fits here.
        self._clock = clock
        self._emit = emit
        self._told = 0.0

    def tick(self, reached: "Reached | None", can_pause: bool) -> bool:
        from .sim.allowance import Ended

        share = reached.share if reached else 0.0
        if share < 1 and self._clock.seconds_left() <= 0:
            raise Ended("LIMIT", reached)
        if share - self._told >= 0.01:
            self._told = share
            self._emit("progress", value=shown_share(share))
        return True


class NoRecord(ValueError):
    """There are no currents that belong to the stored result."""


@dataclass(frozen=True)
class Currents:
    """The record of the run whose fields are calculated: the one that the Lab left, or that of the same run made again."""

    request: dict
    design: dict
    clock: Clock
    emit: Callable[..., None]
    engine: Engine

    @cached_property
    def store(self) -> Store:
        return Store(Path(self.request["root"]))

    @cached_property
    def _report(self) -> dict:
        return lab_results.get_result(self.store, self.request["name"], self.request["result"])["report"]

    @cached_property
    def _stored(self) -> dict:
        """The digests that the stored result has of its waveform and its circuit. Very old ones lack the second."""
        return {key: self._report[key] for key in ("waveform_sha256", "compiled_sha256") if self._report.get(key)}

    @cached_property
    def companion(self) -> dict:
        """The pinned companion suite of a diagnostic result, as keyword arguments. A release result has none, so its calls
        stay the same."""
        from .sim import diagnostic_suite

        digest = self._report.get("diagnostic_suite_digest")
        if not digest:
            return {}
        try:
            snapshot = diagnostic_suite.get_snapshot(self.store, self.request["name"], digest)
            if snapshot.get("revision") != self.request["revision"]:
                raise ValueError("Diagnostic suite snapshot belongs to another revision.")
            spec = snapshot["spec"]
        except (sqlite3.Error, OSError, ValueError, KeyError) as error:
            raise Refused(Code.NOT_REPRODUCED, "The diagnostic suite snapshot of this result is unavailable, so its currents cannot be reproduced.") from error
        return {"diagnostic_spec": spec, "diagnostic_suite_digest": digest}

    def _is_ours(self, digests: dict) -> bool:
        return all(digests.get(key) == value for key, value in self._stored.items())

    def record(self) -> "tuple[Record, dict]":
        """The record and its proof, which says what was given up to make it fit."""
        _ = self.companion
        try:
            return self._read()
        except NoRecord as found:
            logger.info("Simulating again for the currents: %s", found)
        spent = self.clock.seconds
        self._simulate()
        self.clock.restart(spent)
        self.emit("calculating")
        try:
            return self._read()
        except NoRecord as error:
            raise Refused(Code.NOT_REPRODUCED, str(error)) from error

    def _read(self) -> "tuple[Record, dict]":
        name, result = self.request["name"], self.request["result"]
        if text := field_store.missing_record(self.store, name, result):
            raise Refused(Code.NOT_RECORDED, text)
        raw, entry = field_store.record_paths(self.store, name, result)
        try:
            proof = json.loads(entry.read_text())
            if not self._is_ours(proof) or proof["sha256"] != _sha256(raw):
                raise NoRecord("The record belongs to another run or is damaged.")
            proof = self._fitting(raw, proof)
            return self.engine.read(self.design, self.request["settings"], raw, proof, **self.companion), proof
        except Refused:
            raise
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise NoRecord(str(error)) from error

    def _fitting(self, raw: Path, proof: dict) -> dict:
        """The proof of a record that fits into the memory. A longer one is replaced by the samples that count."""
        from .sim.backends.thinning import ROUNDING, Loss, TooManySamples

        most_rows = rows_for(self.engine.bytes_per_row(self.design, self.request["settings"], **self.companion),
                             self.request["memory_bytes"])
        is_thinned = proof["share"] is not None
        if proof["rows"] <= (most_rows if is_thinned else LEAST_ROWS):
            return proof
        work = Path(self.request["work"])
        thinned = work / "thinned.raw", work / "thinned.json"
        before = Loss(proof["share"] or 0.0, proof.get("rounding", 0.0))
        try:
            share, rows = self.engine.thin(raw, thinned[0], most_rows, before)
        except TooManySamples as error:
            raise Refused(Code.TOO_MANY_SAMPLES, str(error)) from error
        proof |= {"sha256": _sha256(thinned[0]), "rows": rows, "share": share, "rounding": before.rounding + ROUNDING}
        thinned[1].write_text(json.dumps(proof))
        self._keep(thinned)
        return proof

    def _keep(self, files: tuple[Path, Path]) -> None:
        if not field_store.replace_record(self.store, self.request["name"], self.request["row"], files):
            raise Superseded

    def _simulate(self) -> None:
        from .sim.allowance import Ended

        self.emit("recording")
        self.clock.restart()
        directory = Path(self.request["work"]) / "run"
        directory.mkdir()
        try:
            report = self.engine.run(self.design, self.request["settings"], Repetition(directory, self.clock, self.emit), True,
                                     **self.companion)
        except Ended as end:
            raise self._ended_early(end) from end
        if report["status"] != "simulated" or not self._is_ours(report):
            raise Refused(NOT_REPRODUCED.code, NOT_REPRODUCED.text)
        self._keep((directory / "record.raw", directory / "record.json"))

    def _ended_early(self, end) -> EndedEarly:
        seconds = self.clock.seconds
        text = texts.ended_text(end.code, end.reached, seconds, self.clock.limit, needed_samples=end.needed_samples,
                                room_samples=end.room_samples)
        return EndedEarly(text, end.code, texts.needs_seconds(end.reached, seconds) if end.code == "LIMIT" else None)


def rows_for(bytes_per_row: int, memory_bytes: int) -> int:
    """How many samples fit into half of the memory of a calculation. The other half is for the meshes."""
    return max(LEAST_ROWS, memory_bytes // 2 // (ROW_COPIES * bytes_per_row + ROW_BYTES))


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def run_request(request: dict, emit: Callable[..., None], engine: Engine) -> None:
    """Find the currents, place, fill and calculate one request; the files stay in its work directory."""
    work, source, settings, name = Path(request["work"]), Path(request["source"]), request["settings"], request["name"]
    design = json.loads((source / "design.json").read_text())
    clock = Clock(lambda: field_store.time_limit(store, name, request["row"]), request["row"]["limit_s"], request["spent_s"])
    currents = Currents(request, design, clock, emit, engine)
    store = currents.store
    record, proof = currents.record()
    options = dict(request["options"])
    with _refusing(Code.NOT_CALCULABLE):
        placed, ignored = _place(engine, design, settings, options.pop("placement", {}), currents.companion)
    record = record.moved(placed)
    traces_key = field_store.key_with_record(request["traces_key"], proof["sha256"])
    field_traces.write(work / "traces", traces_key, record, engine.traces(design, settings, record, **currents.companion),
                       engine.moments(design, settings, record, **currents.companion))
    emit("traced", record=proof["sha256"])
    emit("progress", value=0.1)
    board = work / "board.kicad_pcb"
    if request["filled"]:
        shutil.copyfile(request["filled"], board)
    else:
        with _exclusive(store, KICAD_LOCK) as lock:
            if lock is None:
                emit("deferred")
                return
            with _refusing(Code.NOT_FILLED):
                engine.fill_zones(source, board, clock.seconds_left)
    shutil.copyfile(board, work / "filled.kicad_pcb")
    emit("filled")
    _limit_memory(request["memory_bytes"] + request["threads"] * BYTES_PER_THREAD)

    def progress(_step: str, done: float) -> None:
        emit("progress", value=shown_share(0.2 + 0.8 * min(max(done, 0.0), 1.0)))

    progress("", 0.0)
    room = Room(request["threads"], request["room_bytes"], clock.seconds_left)
    with _refusing(Code.NOT_CALCULABLE):
        found = engine.calculate(design, board, record, placed, engine.options(options), progress, room)
    found.write(work / "data.trcf", result=request["result"], revision=request["revision"])
    notes = [_thinned(proof), *ignored] if proof["share"] else ignored
    limits = found.summary.get("limits", {})
    summary = {**found.summary, "limit_s": clock.limit, "limits": {**limits, "notes": [*limits.get("notes", []), *notes]}}
    (work / "summary.json").write_text(json.dumps(summary, allow_nan=False))
    emit("done")


def _at_most(value: float) -> str:
    """Two digits, rounded up, so that they never promise more than is true."""
    unit = 10.0 ** (math.floor(math.log10(value)) - 1)
    return f"{math.ceil(value / unit * (1 - 1e-9)) * unit:.2g}"


def _thinned(proof: dict) -> str:
    micro = _at_most(1e6 * proof["rounding"])
    return (f"Samples that a straight line replaces within {_at_most(100 * proof['share'])} % of the largest value of each quantity, "
            f"or within {micro} µA or {micro} µV, were left out. Highest values and their moments are those of the samples that stayed; "
            "near fast edges, magnetic fields can differ by a few percent from those of all samples.")


def _place(engine: Engine, design: dict, settings: dict, wanted: dict, companion: dict | None = None) -> tuple[tuple, list[str]]:
    """Place the connections. The project's choices cover all its benches and older boards, so one that does not fit
    this run is named and left out instead of refusing the board."""
    extra = companion or {}
    placed = engine.place(design, settings, {}, **extra)
    possible = {item.id: {tuple(pin) for pin in item.candidates} for item in placed}
    fitting = {item: tuple(pin) for item, pin in wanted.items() if tuple(pin) in possible.get(item, ())}
    ignored = [f"The choice {'.'.join(pin)} for {item} does not fit this run and was left out."
               for item, pin in sorted(wanted.items()) if item not in fitting]
    return (engine.place(design, settings, fitting, **extra) if fitting else placed), ignored


def _limit_memory(reserved_bytes: int) -> None:
    """Let an allocation fail cleanly before the lane has to kill. Only Linux enforces this limit."""
    if sys.platform == "linux":
        import resource

        resource.setrlimit(resource.RLIMIT_DATA, (reserved_bytes, reserved_bytes))


def _yield_to_others() -> None:
    os.nice(19)
    # If the container runs out of memory, the kernel ends this process and not KiCad.
    with contextlib.suppress(OSError):
        Path("/proc/self/oom_score_adj").write_text("1000")


def _end_with(worker: int) -> None:
    """A worker that was killed cannot stop its calculation, so the calculation looks for it."""

    def watch() -> None:
        while os.getppid() == worker:
            time.sleep(0.5)
        os.killpg(0, signal.SIGKILL)

    threading.Thread(target=watch, daemon=True).start()


def main(engine: Callable[[], Engine] = _engine) -> None:
    request = json.loads(sys.stdin.read())
    _end_with(request["worker"])
    _yield_to_others()
    events = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)  # What a library prints must not mix with the events.

    def emit(event: str, **values) -> None:
        events.write(json.dumps({"event": event, **values}) + "\n")
        events.flush()

    try:
        run_request(request, emit, engine())
    except Refused as error:
        emit(**_event("refused", error.reason))
    except EndedEarly as error:
        emit(**_event("failed", error.reason, ended_by=error.ended_by, needs_seconds=error.needs_seconds))
    except KicadKilled as error:
        emit(**_event("killed", KICAD_OUT_OF_MEMORY if error.memory else KICAD_STOPPED))
    except KicadTooSlow:
        emit(**_event("failed", KICAD_TOO_SLOW, ended_by="LIMIT"))
    except MemoryError:
        emit(**_event("failed", OUT_OF_MEMORY))


if __name__ == "__main__":
    with contextlib.suppress(OSError):
        os.nice(10)
    main()
