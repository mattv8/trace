"""The worker's lanes for field calculations and board impedance, beside the queue of KiCad jobs.

A calculation runs in a child process of its own: `python -m tracecad.field_jobs` reads one request from its standard
input and writes one JSON event per line. The lane watches its time and memory, so a crash costs one calculation.
"""

import contextlib
import fcntl
import json
import logging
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
from dataclasses import dataclass
from pathlib import Path

from . import field_store, field_traces, lab_results
from .field_store import ACTIVE, FIELD_LOCK, IMPEDANCE_LOCK, Code, Reason
from .fields import Options
from .jobs import Jobs
from .store import Store
from .worker import KicadKilled, KicadTooSlow

logger = logging.getLogger(__name__)


def memory_limit(platform: str) -> int:
    """Resident bytes of a calculation. On Linux a preview beside it has to fit into the worker container's 2 GB.
    Elsewhere there is no container and freed memory still counts, so the limit only stops a runaway."""
    return 1400 * 1024 * 1024 if platform == "linux" else 3 * 1024**3


MEMORY_BYTES = memory_limit(sys.platform)
RESERVED_BYTES = MEMORY_BYTES + 400 * 1024 * 1024  # Also counts what the solver libraries reserve but never touch.
OVERHEAD_SECONDS = 120  # Recording the circuit again and filling the zones, on top of the calculation's own budget.
MAX_DATA_BYTES = 8 * 1024 * 1024
MAX_TRACE_BYTES = 64 * 1024 * 1024
MAX_ATTEMPTS = 2
MAX_IMPEDANCE_BYTES = 4 * 1024 * 1024
POLL_SECONDS = 0.25
IDLE_SECONDS = 1.0
EXIT_SECONDS = 5.0  # For a child that has closed its output.
SETTLED_NS = 2 * 10**9  # Older than any file system's clock tick, so a later change shows in the time of the file.
SOLVER_THREADS = "2"
THREAD_VARIABLES = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS")
OUT_OF_MEMORY = Reason(Code.TOO_LARGE, "This board is too large for the memory available here. If mesh_mm, refine or detail fine "
                                       "was set, start it again without them: they need more memory.")
KICAD_OUT_OF_MEMORY = Reason(Code.TOO_LARGE, "KiCad ran out of memory while it filled the copper areas of the board. Update "
                                             "the renders, then start the calculation again: it uses their filled board.")
KICAD_TOO_SLOW = Reason(Code.TIMEOUT, "KiCad took too long to fill the copper areas of the board. Update the renders, then "
                                      "start the calculation again: it uses their filled board.")
TOO_MUCH_DATA = Reason(Code.TOO_LARGE, "This board has more copper than the 8 MiB of field data can hold.")
STOPPED_TWICE = Reason(Code.STOPPED_TWICE, "The worker stopped twice during this calculation, so it was given up. "
                                           "Start it again to retry.")
CRASHED = Reason(Code.CRASHED, "The calculation stopped with an internal error. Start it again to retry.")


def _event(name: str, reason: Reason) -> dict:
    return {"event": name, "code": reason.code, "reason": reason.text}


class Refused(ValueError):
    def __init__(self, code: Code, text: str):
        super().__init__(text)
        self.reason = Reason(code, text or "This board was refused without a reason.")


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
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
            return
        yield lock.fileno()


def _resident_bytes(pid: int) -> int:
    try:
        if sys.platform == "linux":
            return int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        listing = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, check=False)
        return int(listing.stdout) * 1024
    except (OSError, ValueError, IndexError):
        return 0


class _Requests:
    """The open requests of all projects. A database that had none is not read again before it changes, so that an idle
    worker costs one look at a file per project."""

    def __init__(self, store: Store, statement: str):
        self.store = store
        self.statement = statement
        self.empty_since: dict[Path, int] = {}

    def oldest(self) -> tuple[str, dict] | None:
        found = []
        for path in (Path(self.store.root) / "projects").glob("*/lab-fields/fields.sqlite3"):
            name = path.parent.parent.name
            try:
                changed = path.stat().st_mtime_ns
                if self.empty_since.get(path) == changed:
                    continue
                rows = field_store.query(self.store, name, self.statement)
            except (OSError, ValueError, sqlite3.Error) as error:
                logger.warning("Field requests of %s cannot be read: %s", name, type(error).__name__)
                continue
            found += [(name, row) for row in rows]
            if not rows and time.time_ns() - changed > SETTLED_NS:
                self.empty_since[path] = changed
        return min(found, key=lambda item: item[1]["requested"], default=None)


class FieldLane:
    """Runs at most one field calculation of a store at a time, and none ahead of a waiting KiCad job."""

    command = (sys.executable, "-m", "tracecad.field_jobs")

    def __init__(self, store: Store):
        self.store = store
        self.stopping = threading.Event()
        self.child: subprocess.Popen | None = None
        self._requests = _Requests(store, "SELECT * FROM fields WHERE state IN ('waiting', 'recording', 'calculating')")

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
        if self._next() is None or Jobs(self.store).is_pending():
            return False
        with _exclusive(self.store, FIELD_LOCK) as lock:
            if lock is None or (chosen := self._next()) is None:
                return False
            self._run(*chosen, lock, waits_for_kicad=True)
            return True

    def run_result(self, name: str, result: str) -> None:
        """Calculate this waiting result now, unless a worker is busy; the command line uses it without a worker."""
        with _exclusive(self.store, FIELD_LOCK) as lock:
            if lock is None:
                return
            for row in field_store.query(self.store, name, "SELECT * FROM fields WHERE result = ?", (result,)):
                if row["state"] == "waiting" or row["state"] in ACTIVE:
                    self._run(name, row, lock, waits_for_kicad=False)

    def _next(self) -> tuple[str, dict] | None:
        return self._requests.oldest()

    def _run(self, name: str, row: dict, lock: int, *, waits_for_kicad: bool) -> None:
        """`waits_for_kicad`: whether the next try comes only after the KiCad jobs. If not, each try counts."""
        # With the lock in hand, a row that says it is running was left behind by a worker that stopped.
        if row["state"] in ACTIVE and not field_store.put_back(self.store, name, row, row["attempts"]):
            return
        if row["attempts"] >= MAX_ATTEMPTS:
            self._end(name, row, "failed", STOPPED_TWICE)
            return
        started = time.time()
        row = {**row, "attempts": row["attempts"] + 1}
        directory = field_store.folder(self.store, name)
        for abandoned in directory.glob(".work-*"):
            shutil.rmtree(abandoned, ignore_errors=True)
        try:
            key = field_store.fields_key(self.store, name, row)
            if not field_store.update(self.store, name, row, state="recording", code=None, reason=None, progress=0, started=started,
                                      finished=None, attempts=row["attempts"], key=key):
                return
            with tempfile.TemporaryDirectory(prefix=".work-", dir=directory, ignore_cleanup_errors=True) as work:
                self._calculate(name, row, Path(work), lock, waits_for_kicad)
        except Superseded:
            logger.info("Field calculation replaced: project=%s result=%s", name, row["result"][:12])
        except Exception as error:  # noqa: BLE001 - every request must reach an end that a person can read
            logger.warning("Field calculation failed: project=%s error=%s", name, type(error).__name__)
            self._end(name, row, "failed", CRASHED)

    def _end(self, name: str, row: dict, state: str, reason: Reason) -> None:
        field_store.update(self.store, name, row, state=state, code=reason.code, reason=reason.text,
                           finished=time.time())
        field_store.prune(self.store, name)
        logger.info("Field calculation ended: project=%s result=%s state=%s", name, row["result"][:12], state)

    def _request(self, name: str, row: dict, work: Path) -> dict:
        revision, options = row["revision"], json.loads(row["options"])
        summary = lab_results.get_summary(self.store, name, row["result"])
        kept = field_store.board_path(self.store, name, revision)
        filled = kept if kept.is_file() else Jobs(self.store).filled_board(name, revision)
        return {"result": row["result"], "revision": revision, "settings": summary["settings"], "options": options,
                "waveform_sha256": summary["waveform_sha256"],
                "traces_key": field_store.traces_key(self.store, name, row), "work": str(work), "worker": os.getpid(),
                "source": str(self.store.source(name, revision)), "filled": str(filled) if filled else None}

    def _calculate(self, name: str, row: dict, work: Path, lock: int, waits_for_kicad: bool) -> None:
        try:
            request = self._request(name, row, work)
        except FileNotFoundError:
            raise Superseded from None
        budget = Options.from_json(request["options"]).seconds + OVERHEAD_SECONDS
        # A child that is killed cannot tidy up, so its temporary files go where the lane removes them.
        temporary = work / "tmp"
        temporary.mkdir()
        self.child = subprocess.Popen(
            self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True, pass_fds=(lock,),
            env={**os.environ, **dict.fromkeys(THREAD_VARIABLES, SOLVER_THREADS), "TMPDIR": str(temporary)})
        try:
            outcome = self._watch(name, row, request, budget, waits_for_kicad)
        finally:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.child.pid, signal.SIGKILL)
            self.child.wait()
            self.child.stdout.close()
        # Killed beside a KiCad job, it or its own KiCad did not fit next to it. Alone it may, so it waits for that job.
        beside_kicad = outcome is not None and outcome["event"] == "killed" and Jobs(self.store).is_pending()
        if outcome is None or (beside_kicad and waits_for_kicad):
            field_store.put_back(self.store, name, row, row["attempts"] - 1)
        elif beside_kicad and row["attempts"] < MAX_ATTEMPTS:
            field_store.put_back(self.store, name, row, row["attempts"])
        elif outcome["event"] == "done":
            self._publish(name, row, work)
        else:
            state = "refused" if outcome["event"] == "refused" else "failed"
            self._end(name, row, state, Reason(Code(outcome["code"]), outcome["reason"]))

    def _publish(self, name: str, row: dict, work: Path) -> None:
        if (work / "data.trcf").stat().st_size > MAX_DATA_BYTES:
            self._end(name, row, "failed", TOO_MUCH_DATA)
            return
        if field_store.publish(self.store, name, row, work, json.loads((work / "summary.json").read_text())):
            logger.info("Field calculation ready: project=%s result=%s", name, row["result"][:12])

    def _watch(self, name: str, row: dict, request: dict, budget: float, waits_for_kicad: bool) -> dict | None:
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
        deadline = time.monotonic() + budget
        written = state, progress = "recording", 0.0
        is_filling = False
        while True:
            if self.stopping.is_set():
                return None
            if time.monotonic() > deadline:
                return _event("failed", Reason(Code.TIMEOUT, f"The calculation took longer than {budget:.0f} s and was stopped. "
                                                             "Choose a larger mesh_mm, or allow more time with max_seconds."))
            if _resident_bytes(child.pid) > MEMORY_BYTES:
                return _event("failed", OUT_OF_MEMORY)
            try:
                event = events.get(timeout=POLL_SECONDS)
                while event and event["event"] == "progress" and not events.empty():
                    event = events.get()  # Only the newest progress is worth a write.
            except queue.Empty:
                event = {"event": "alive"}
            if event is None:
                return self._died(child)
            match event["event"]:
                case "recorded":
                    self._keep_traces(name, row, Path(request["work"]))
                    state = "calculating"
                    is_filling = request["filled"] is None
                case "filled":
                    is_filling = False
                    field_store.adopt(self.store, name, row, Path(request["work"]) / "filled.kicad_pcb",
                                      field_store.board_path(self.store, name, row["revision"]))
                case "progress":
                    progress = event["value"]
                case "alive":
                    pass
                case _:
                    return event
            if written == (state, progress):
                wanted = field_store.is_wanted(self.store, name, row)
            else:
                wanted = field_store.update(self.store, name, row, state=state, progress=progress)
                written = state, progress
            if not wanted:
                raise Superseded
            if is_filling and waits_for_kicad and events.empty() and Jobs(self.store).is_pending():
                return None

    def _keep_traces(self, name: str, row: dict, work: Path) -> None:
        field_store.adopt(self.store, name, row, work / "traces", field_store.traces_path(self.store, name, row["result"]))

    @staticmethod
    def _died(child: subprocess.Popen) -> dict:
        with contextlib.suppress(subprocess.TimeoutExpired):
            if child.wait(EXIT_SECONDS) == -signal.SIGKILL:
                return _event("killed", OUT_OF_MEMORY)
        return _event("failed", CRASHED)


def _kisi(board: Path, stack: dict, nets: list[str], precise: bool) -> dict:
    from . import impedance

    return impedance.calculate(board, stack, nets, precise=precise)


class ImpedanceLane:
    """Asks kisi for the impedance of boards whose fields are ready. It waits in a thread of its own, because kisi
    shares the emulator with firmware runs and lets them go first."""

    def __init__(self, store: Store, calculate: Callable[[Path, dict, list[str], bool], dict] = _kisi):
        self.store = store
        self.calculate = calculate
        self.stopping = threading.Event()
        self._requests = _Requests(store, "SELECT * FROM impedance WHERE state IN ('waiting', 'calculating')")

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
        if self._requests.oldest() is None:
            return False
        with _exclusive(self.store, IMPEDANCE_LOCK) as lock:
            if lock is None or (chosen := self._requests.oldest()) is None:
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
def lanes(store: Store):
    """Run both lanes in threads while the caller does the KiCad jobs."""
    running = [FieldLane(store), ImpedanceLane(store)]
    threads = [threading.Thread(target=lane.work, daemon=True, name=type(lane).__name__) for lane in running]
    for thread in threads:
        thread.start()
    try:
        yield
    finally:
        for lane in running:
            lane.stop()
        # The field lane ends its child and puts the request back. kisi's call cannot be cut short and dies with us.
        threads[0].join(timeout=5)


@dataclass(frozen=True)
class Engine:
    """What one calculation needs from the simulation and the field solver."""

    record: Callable
    traces: Callable
    moments: Callable
    place: Callable
    options: Callable
    calculate: Callable
    fill_zones: Callable


def _engine() -> Engine:
    from .fields import calculate
    from .sim.placement import place
    from .sim.record import moments, record, traces
    from .worker import fill_zones

    return Engine(record, traces, moments, place, Options.from_json, calculate, fill_zones)


def run_request(request: dict, emit: Callable[..., None], engine: Engine) -> None:
    """Record, place, fill and calculate one request; the files stay in its work directory."""
    work, source, settings = Path(request["work"]), Path(request["source"]), request["settings"]
    design = json.loads((source / "design.json").read_text())
    with _refusing(Code.NOT_REPRODUCED):
        record = engine.record(design, settings)
        if record.waveform_sha256 != request["waveform_sha256"]:
            raise ValueError("The simulation no longer gives the stored waveform. Run the Lab again.")
    options = dict(request["options"])
    with _refusing(Code.NOT_CALCULABLE):
        placed, ignored = _place(engine, design, settings, options.pop("placement", {}))
    record = record.moved(placed)
    field_traces.write(work / "traces", request["traces_key"], record, engine.traces(design, settings, record),
                       engine.moments(design, settings, record))
    if (work / "traces").stat().st_size > MAX_TRACE_BYTES:
        # The empty file says that they were left out. A missing one would start the calculation again.
        field_traces.write(work / "traces", request["traces_key"], record, [], [])
    emit("recorded")
    emit("progress", value=0.1)
    board = work / "board.kicad_pcb"
    if request["filled"]:
        shutil.copyfile(request["filled"], board)
    else:
        with _refusing(Code.NOT_FILLED):
            engine.fill_zones(source, board)
    shutil.copyfile(board, work / "filled.kicad_pcb")
    emit("filled")
    _limit_memory()

    def progress(_step: str, done: float) -> None:
        emit("progress", value=round(0.2 + 0.8 * min(max(done, 0.0), 1.0), 3))

    progress("", 0.0)
    with _refusing(Code.NOT_CALCULABLE):
        found = engine.calculate(design, board, record, placed, engine.options(options), progress)
    found.write(work / "data.trcf", result=request["result"], revision=request["revision"])
    summary = dict(found.summary)
    if ignored:
        limits = summary.get("limits", {})
        summary["limits"] = {**limits, "notes": [*limits.get("notes", []), *ignored]}
    (work / "summary.json").write_text(json.dumps(summary, allow_nan=False))
    emit("done")


def _place(engine: Engine, design: dict, settings: dict, wanted: dict) -> tuple[tuple, list[str]]:
    """Place the connections. The project's choices cover all its benches and older boards, so one that does not fit
    this run is named and left out instead of refusing the board."""
    placed = engine.place(design, settings, {})
    possible = {item.id: {tuple(pin) for pin in item.candidates} for item in placed}
    fitting = {item: tuple(pin) for item, pin in wanted.items() if tuple(pin) in possible.get(item, ())}
    ignored = [f"The choice {'.'.join(pin)} for {item} does not fit this run and was left out."
               for item, pin in sorted(wanted.items()) if item not in fitting]
    return (engine.place(design, settings, fitting) if fitting else placed), ignored


def _limit_memory() -> None:
    """Let an allocation fail cleanly before the lane has to kill. Only Linux enforces this limit."""
    if sys.platform == "linux":
        import resource

        resource.setrlimit(resource.RLIMIT_DATA, (RESERVED_BYTES, RESERVED_BYTES))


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
    except KicadKilled:
        emit(**_event("killed", KICAD_OUT_OF_MEMORY))
    except KicadTooSlow:
        emit(**_event("failed", KICAD_TOO_SLOW))
    except MemoryError:
        emit(**_event("failed", OUT_OF_MEMORY))


if __name__ == "__main__":
    main()
