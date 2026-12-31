"""The Lab runs of this process: their queue, their threads, what they may use, and how they end.

A waiting run is an entry in the queue. With its first place it gets a thread of its own. One more thread, the watcher,
gives long runs their row, writes progress and reads what other processes ask for, once a second.
"""

import errno
import json
import logging
import shutil
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from .. import lab_results
from ..identity.accounting import (
    close_abandoned_usage,
    close_settled_usage,
    close_usage,
    has_succeeded,
    open_usage,
)
from ..identity.context import current
from . import NOBODY, ending, limit, rows, texts
from .ending import SUBMISSION, reason
from .run import OPEN_STATES, Order, Run, RunAllowance
from .turns import Turn, Turns

_LOG = logging.getLogger(__name__)
ROW_AFTER_SECONDS = 1.0  # Of work. Shorter runs leave nothing behind.
WATCH_SECONDS = 0.25
EXCHANGE_SECONDS = 1.0
RELEASE_SECONDS = 5.0
STORE_SECONDS = 60.0  # As long as a result is tried again while the database is busy.
STORE_AGAIN_SECONDS = 1.0
FULL_BYTES = 1024 * 1024
USAGE_AGAIN_SECONDS = (1, 5, 30, 120, 600, 1800)
MAX_RECENT = 50  # Runs without a row that this process still remembers.
MAX_REPORTS = 20  # Of these, and of private designs, that it still holds.
PRIVATE_BYTES = 256 * 1024 * 1024
ENDS = {"STOPPED": "stopped", "LIMIT": "limit", "MEMORY": "memory", "DISK": "memory"}


class IdTaken(RuntimeError):
    def __init__(self):
        super().__init__("id: another simulation has this id already")


class Runs:
    """All Lab runs that this process owns, for one store."""

    def __init__(self, store, places: int | None = None):
        from ..sim.host import solver_lanes

        self.store = store
        self.on_server = False
        self.remote = False
        self.offline = False
        self.identity_db: str | None = None
        self.places = places or solver_lanes()
        self._turns = Turns(self.places)
        self._lock = threading.RLock()
        self._starting: set[tuple[str, str]] = set()
        self._has_started = threading.Condition(self._lock)
        self._open: dict[tuple[str, str], Run] = {}
        self._run_of: dict[int, Run] = {}  # By the identity of its turn.
        self._ending: dict[tuple[str, str], Run] = {}  # Ended, but their row does not say so yet.
        self._settling: set[tuple[str, str]] = set()
        self._tried_since: dict[tuple[str, str], float] = {}  # To hand over the files of a run that is being settled.
        self._recent: OrderedDict[tuple[str, str], tuple[dict, dict | None]] = OrderedDict()
        self._projects: set[str] = set()
        self._threads: set[threading.Thread] = set()
        self._without_thread: list[Run] = []
        self._watcher: threading.Thread | None = None
        self._owner: rows.Owner | None = None
        self._owner_lock = threading.Lock()

    # The owner

    @property
    def owner(self) -> str:
        """The id under which this process owns runs. The first use locks it and settles what dead processes left."""
        with self._owner_lock:
            is_new = self._owner is None
            if is_new:
                self._owner = rows.Owner(self.store)
            owner = self._owner.id
        if is_new:
            ending.tidy(self.store, self._settle)
        return owner

    def serve(self, identity_db: str | None, *, sim_worker: bool = False) -> None:
        """This process is the web server."""
        self.on_server, self.identity_db = True, identity_db
        self.remote = sim_worker

    def settle_at_start(self) -> None:
        """End what killed servers left, in the projects and then in the books. Neither may keep the server from starting."""
        if self.remote and self.identity_db is not None:
            from . import receipts

            previous = receipts.open_jobs(self.identity_db)
            self._in_background(partial(receipts.recover, self.store, self.identity_db, previous))
        self._in_background(self._settle_last_server)

    def _settle_last_server(self) -> None:
        from .. import field_store

        # This thread has no HTTP request context, but recovery can also hand a stored result to fields.
        with field_store.worker_solver(self.store if self.remote else None):
            self.owner  # noqa: B018 - its first use settles the runs
        if self.identity_db is not None and not self.remote:
            self._close_books()

    def _close_books(self) -> None:
        """Runs that a row knows are closed as their row says. Only then follow those that nobody knows."""
        living = set()
        for name in rows.projects(self.store):
            for row in rows.read(self.store, name, "usage IS NOT NULL"):
                if row["state"] in OPEN_STATES:
                    living.add(row["usage"])
                else:
                    close_settled_usage(self.identity_db, row["usage"], row["seconds"], succeeded=ending.has_succeeded(self.store, name, row))
        with self._lock:
            living |= {run.usage.job_id for run in self._open.values() if run.usage}
        close_abandoned_usage(self.identity_db, living)

    @property
    def is_working(self) -> bool:
        """Whether a run still has its thread, also a stopped one whose built-in circuit is not through yet."""
        return bool(self._threads)

    def release(self) -> None:
        """At the orderly end of a program that has no open run: leave no file behind."""
        for thread in list(self._threads):
            thread.join(RELEASE_SECONDS)
        with self._owner_lock:
            if self._owner is not None and not self._open and not self._ending:
                self._owner.release()
                self._owner = None

    def _close_settled(self, row: dict, succeeded: bool) -> None:
        if self.identity_db is not None:
            self._in_background(partial(close_settled_usage, self.identity_db, row["usage"], row["seconds"], succeeded=succeeded))

    # Starting

    def accept_reserved(self, name: str, run_id: str, load: Callable[[], Run | None]) -> None:
        """Load and enter a worker reservation while marking its start in progress."""
        key = name, run_id
        with self._lock:
            self._starting.add(key)
        try:
            run = load()
            if run is not None:
                self._enter(run)
        finally:
            with self._lock:
                self._starting.discard(key)

    def start(self, order: Order) -> Run | None:
        """Accept a run for the member who asks. None if it is known already: an id starts one run only."""
        member = current()
        run = Run(order, member, self._first_limit(order), **({"id": order.id} if order.id else {}))
        with self._alone(run):
            if order.id and self.is_known(run):
                return None
            if self.remote:
                return self._enqueue(run)
            self.owner  # noqa: B018 - lock the owner's file before a row can name it
            run.usage = open_usage(order.name, "simulation" if order.kind == SUBMISSION else order.kind)
            try:
                self._enter(run)
            except RuntimeError:
                self._close_usage(run, succeeded=False)
                raise
        return run

    def _enqueue(self, run: Run) -> Run:
        from . import orders, worker
        from .answers import WorkerUnavailable

        order = run.order
        payload = orders.encode(order)
        if not worker.available(self.store):
            raise WorkerUnavailable
        run.usage = open_usage(order.name, "simulation" if order.kind == SUBMISSION else order.kind)
        try:
            row = {**self.row(run), "owner": rows.QUEUE, "home": rows.QUEUE, "on_server": rows.OFFLINE}
            expired = rows.insert(self.store, order.name, row, payload=payload)
        except Exception:
            self._close_usage(run, succeeded=False)
            raise
        for directory in expired:
            ending.remove_files(directory)
        return run

    @contextmanager
    def _alone(self, run: Run) -> Iterator[None]:
        """One start of an id at a time: the second of two equal requests finds the run of the first."""
        with self._has_started:
            self._has_started.wait_for(lambda: run.key not in self._starting)
            self._starting.add(run.key)
        try:
            yield
        finally:
            with self._has_started:
                self._starting.discard(run.key)
                self._has_started.notify_all()

    def is_known(self, run: Run) -> bool:
        """Whether there is a run with this id for the same request. IdTaken if it is for another one."""
        row = self.find(run.order.name, run.id)
        if row is not None and row["request"] != run.request:
            raise IdTaken
        return row is not None

    def _enter(self, run: Run) -> None:
        with self._lock:
            self._open[run.key] = run
            self._projects.add(run.order.name)
            run.turn = self._turns.enter((run.member.user_id if run.member else None, run.order.source), time.monotonic())
            run.turn.can_pause = not run.order.is_built_in
            self._run_of[id(run.turn)] = run
            self._fill()
            self._watch()
        if run.started is None:
            self._line_up(run)

    def _first_limit(self, order: Order) -> float | None:
        if order.is_built_in:
            return None
        return order.max_seconds if order.max_seconds is not None else limit(self.store, order.name)

    def _line_up(self, run: Run) -> None:
        """Give a run its row because it has to wait, unless too many wait already."""
        if run.has_row:
            return
        try:
            self.keep_row(run)
        except rows.TooManyWaiting:
            with self._lock:
                if run.started is None and run.is_open:
                    del self._open[run.key]
                    self._leave(run)
                    raise
        except (sqlite3.Error, OSError) as error:
            _LOG.warning("Lab run %s waits without a row: %s", run.id, type(error).__name__)

    def _fill(self) -> None:
        self._begin(self._turns.fill(time.monotonic()))

    def _begin(self, turns: list[Turn]) -> None:
        for turn in turns:
            run = self._run_of[id(turn)]
            run.state = "running"
            run.clock.start()
            if run.started is None:
                run.started = time.time()
                thread = threading.Thread(target=self._work, args=(run,), name=f"lab-run-{run.id[:8]}", daemon=True)
                self._threads.add(thread)
                try:
                    thread.start()
                except RuntimeError as error:
                    _LOG.error("Lab run %s got no thread: %s", run.id, error)
                    self._threads.discard(thread)
                    self._without_thread.append(run)  # The watcher ends it: here somebody else's run may be at work.

    def _leave(self, run: Run) -> None:
        if self._run_of.pop(id(run.turn), None) is not None:
            self._turns.leave(run.turn)
            self._fill()

    # Working

    def _work(self, run: Run) -> None:
        directory = self._directory(run)
        try:
            if self.offline and not rows.begin(self.store, run.order.name, run.id, self.owner, run.started):
                self._vanish(run)
                return
            if run.order.bulk and not run.has_row:
                self.keep_row(run)
            if run.order.bulk:
                if run.stop_by is not None:
                    self._end(run, "stopped", self._why_stopped(run))
                if not run.is_open or not run.has_row:
                    return
            self._simulate(run, directory)
        except Exception as error:  # noqa: BLE001 - whatever happens, the run has to end
            # The text of an exception can quote a private model.
            _LOG.error("Lab run %s: %s", run.id, type(error).__name__, exc_info=None if run.order.is_private else error)
        finally:
            self._give_up(run)
            self._finish(run)
            self._threads.discard(threading.current_thread())

    def _finish(self, run: Run) -> None:
        """Free the place, the disk and the books after a run has ended."""
        with self._lock:
            self._leave(run)
        self._remove_files(run)
        self._close_usage(run, succeeded=run.state == "done" and has_succeeded(run.report or {}))

    def _directory(self, run: Run) -> Path:
        return rows.folder(self.store, run.order.name) / self.owner / run.id

    def _simulate(self, run: Run, directory: Path) -> None:
        from ..sim.allowance import Ended

        order = run.order
        try:
            if order.is_built_in:
                report = order.work()
            else:
                self._make_folder(order.name, directory)
                report = order.work(RunAllowance(self.tick, run, directory, self._memory_bytes(order)))
        except Ended as end:
            seconds = run.clock.seconds()
            text = texts.ended_text(end.code, end.reached or run.reached, seconds, run.max_seconds,
                                    needed_samples=end.needed_samples, room_samples=end.room_samples)
            self._end(run, ENDS[end.code], reason(end.code, text))
            return
        except rows.NoProject:
            self._vanish(run)
            return
        except OSError as error:
            if error.errno != errno.ENOSPC:
                raise
            self._end(run, "memory", reason("DISK", texts.ended_text("DISK", run.reached, run.clock.seconds())))
            return
        except ValueError as error:
            run.error = error
            self._end(run, "failed", reason("INVALID", texts.invalid_text(error)))
            return
        with self._lock:
            run.clock.pause()  # Storing it is no work of the run.
            self._turns.give_back(run.turn)
            self._fill()
        if order.profile == "legacy-passive":
            # This MCP operation returns the original points, not a saved Lab waveform.
            run.report = report
            if self.offline:
                with self._lock:
                    if run.stop_by is None:
                        run.result = ""
                failure = self._try(partial(self._claim, run), time.monotonic() + STORE_SECONDS)
                if run.result is None:
                    self._end(run, "stopped", self._why_stopped(run))
                    return
                if failure is not None:
                    run.result = None
                    self._end(run, "failed", reason("NOT_STORED", failure))
                    return
            self._end(run, "done")
        else:
            self._store(run, {**report, "revision": order.revision}, json.dumps(report, allow_nan=False, sort_keys=True, separators=(",", ":")), directory)

    def _make_folder(self, name: str, directory: Path) -> None:
        with self._lock:  # Another run of this process may just remove the empty folders around it.
            rows.make_folder(self.store, name, directory.parent.name, directory.name)

    def _remove_files(self, run: Run) -> None:
        """Everything but a report that is still offered: the currents beside it can take gigabytes."""
        directory = self._directory(run)
        if run.offers_a_file:
            for path in directory.glob("*"):
                if path.name != ending.REPORT:
                    path.unlink(missing_ok=True) if path.is_file() else shutil.rmtree(path, ignore_errors=True)
            return
        with self._lock:
            shutil.rmtree(directory, ignore_errors=True)
            ending.remove_empty(directory.parent, directory.parents[1])

    def _memory_bytes(self, order: Order) -> int:
        """Half of the machine for the one run that is being evaluated. Private solvers work side by side and share it."""
        from ..sim.host import memory_bytes

        half = memory_bytes() // 2
        return max(PRIVATE_BYTES, half // self.places) if order.is_private else half

    def tick(self, run: Run, reached, can_pause: bool) -> bool:
        """See Allowance.tick. A run gives way here and nowhere else, so its place goes over in one step."""
        from ..sim.allowance import Ended

        now = time.monotonic()
        with self._lock:
            if reached is not None and (run.reached is None or reached.share >= run.reached.share):
                run.reached = reached
            if run.stop_by is not None:
                raise Ended("STOPPED", run.reached)
            turn = run.turn
            turn.can_pause = can_pause
            is_solving = run.reached is None or run.reached.share < 1
            if turn.works and is_solving and run.clock.seconds() >= run.max_seconds:
                raise Ended("LIMIT", run.reached)
            if turn.works and can_pause:
                return self._keeps_place(run, now)
            if not turn.works and not can_pause:
                self._turns.insist(turn, now)
                self._begin([turn])
            return turn.works

    def _keeps_place(self, run: Run, now: float) -> bool:
        is_large = run.order.is_digital and run.reached is not None and run.reached.share < 1
        if is_large and not self._turns.takes_large_room(run.turn, now):
            self._paused(run)
            self._fill()
            return False
        chosen = self._turns.gives_way(run.turn, now)
        if chosen is None:
            return True
        self._paused(run)
        self._begin([chosen])
        return False

    @staticmethod
    def _paused(run: Run) -> None:
        run.state = "waiting"
        run.clock.pause()

    # Ending

    def _end(self, run: Run, state: str, why: dict | None = None) -> bool:
        """End a run once. False if it had ended, or if its result is being stored and this end is not `done`."""
        with run.row_lock:
            with self._lock:
                if not run.is_open or (state != "done" and run.result is not None):
                    return False
                run.clock.pause()
                run.state, run.reason, run.ended = state, why, time.time()
                if state == "done" and (why is not None or run.order.profile == "legacy-passive"):
                    run.result, run.report_until = None, run.ended + rows.KEPT_SECONDS
                self._open.pop(run.key, None)
                if not run.turn.works:
                    self._leave(run)  # Or the next free place would start it again.
                if (not run.has_row or run.order.is_private) and not run.is_double:
                    self._remember(run)
                if run.has_row:
                    self._ending[run.key] = run
            if run.has_row:
                self._keep_report(run)
                self._write_end(run)
        run.finished.set_result(None)
        return True

    def _give_up(self, run: Run) -> None:
        """Nothing better is known about a run that is still open when its thread ends."""
        if run.result is None:
            self._end(run, "failed", reason("CRASHED", texts.CRASHED))
        else:
            self._end(run, "done", None if run.is_stored else reason("NOT_STORED", texts.NOT_STORED))

    @staticmethod
    def _why_stopped(run: Run) -> dict:
        return reason("STOPPED", texts.ended_text("STOPPED", run.reached, run.clock.seconds()))

    def _write_end(self, run: Run) -> None:
        values = {**self._changing(run), "result": run.result, "submitted": run.submitted, "report_until": run.report_until,
                  "reason": run.reason and json.dumps(run.reason), "stop_by": run.stop_by, "ended": run.ended}
        try:
            if self.offline:
                succeeded = run.state == "done" and has_succeeded(run.report or {})
                rows.finish(self.store, run.order.name, run.id, self.owner, values, succeeded)
            else:
                rows.write(self.store, run.order.name, run.id, self.owner, values, "1" if run.state == "done" else "result IS NULL")
        except (sqlite3.Error, OSError) as error:
            _LOG.warning("The end of Lab run %s cannot be written yet: %s", run.id, type(error).__name__)
            return  # The watcher tries again.
        with self._lock:
            self._ending.pop(run.key, None)

    def _vanish(self, run: Run) -> None:
        """The project or the row is gone: end without a trace."""
        with self._lock:
            run.has_row = False
            run.stop_by = run.stop_by or NOBODY
        self._end(run, "stopped", self._why_stopped(run))

    def _remember(self, run: Run) -> None:
        """A run without a row can still be asked for in this process, for as long as there is room."""
        report = run.report if run.report_until else None
        self._recent[run.key] = self.row(run), report
        while len(self._recent) > MAX_RECENT:
            self._recent.popitem(last=False)
        with_report = [key for key, (_, kept) in self._recent.items() if kept is not None]
        for key in with_report[:-MAX_REPORTS]:
            self._recent[key] = self._recent[key][0], None

    def _keep_report(self, run: Run) -> None:
        if not run.offers_a_file:
            return
        deadline = time.monotonic() + STORE_SECONDS
        while True:
            try:
                ending.write_report(self.store, run.order.name, self.owner, run.id, run.report)
                return
            except OSError as error:
                if self.offline and time.monotonic() < deadline:
                    time.sleep(STORE_AGAIN_SECONDS)
                    continue
                _LOG.warning("Lab report of run %s: %s", run.id, type(error).__name__)
                if self.offline:
                    run.report_until = None
                    if run.order.kind != SUBMISSION or run.submitted in (None, ending.TOO_LARGE, ending.NOT_WRITTEN):
                        run.state = "failed"
                    run.reason = reason("NOT_STORED", texts.NOT_STORED)
                else:
                    with self._lock:
                        self._remember(run)
                return

    def _store(self, run: Run, report: dict, body: str, directory: Path) -> None:
        order = run.order
        if not run.is_open:  # A built-in circuit that was stopped has finished its last seconds.
            return
        run.report = report
        with self._lock:
            if run.stop_by is None:
                run.result = lab_results.result_id(order.revision, body)
        deadline = time.monotonic() + STORE_SECONDS
        failure = self._try(partial(self._claim, run), deadline)
        if run.result is None:
            self._end(run, "stopped", self._why_stopped(run))
            return
        # From here on Stop, limit and memory change nothing.
        if order.is_private or lab_results.is_too_large(body):
            failure = texts.PRIVATE if order.is_private else texts.TOO_LARGE
        elif failure is None:
            failure = self._try(partial(self._write_result, run, body), deadline)
        run.is_stored = failure is None
        if run.is_stored:
            ending.hand_over(self.store, order.name, run.result, order.design, directory, self._patience())
        self._submit(run)
        if order.on_result is not None:
            order.on_result(report, run.result if run.is_stored else None)
        self._end(run, "done", failure and reason("NOT_STORED", failure))

    def _claim(self, run: Run) -> str | None:
        """Write the result's id into the row, or take it back if another process asked for Stop first."""
        with run.row_lock:
            if run.result is None or not run.has_row:
                return None
            is_there, stop_by = rows.claim(self.store, run.order.name, run.id, self.owner, run.result)
            if stop_by is not None:
                with self._lock:
                    run.result, run.stop_by = None, stop_by
            elif not is_there:
                run.has_row = False
                return texts.NOT_STORED
        return None

    def _write_result(self, run: Run, body: str) -> str | None:
        order = run.order
        if not rows.has_project(self.store, order.name):
            return texts.NOT_STORED
        options = {"bulk": True} if order.bulk else {}
        lab_results.remember(self.store, order.name, order.revision, order.source, body, run.report,
                             run_seconds=run.clock.seconds(), **options)
        return None

    @staticmethod
    def _patience() -> Callable[[], bool]:
        """For a step that is tried again for as long as a result is."""
        deadline = time.monotonic() + STORE_SECONDS

        def tries_again() -> bool:
            if time.monotonic() >= deadline:
                return False
            time.sleep(STORE_AGAIN_SECONDS)
            return True

        return tries_again

    def _try(self, step: Callable[[], str | None], deadline: float) -> str | None:
        """A step of storing a result, again and again while the database is busy. Returns why the result is not stored."""
        while True:
            try:
                return step()
            except sqlite3.OperationalError as error:
                if time.monotonic() < deadline:
                    time.sleep(STORE_AGAIN_SECONDS)
                    continue
                _LOG.warning("Lab result storage: %s", type(error).__name__)
                return self._why_not_stored(error)
            except Exception as error:  # noqa: BLE001 - storage cannot change simulation outcomes
                _LOG.warning("Lab result storage: %s", type(error).__name__)
                return self._why_not_stored(error)

    def _why_not_stored(self, error: Exception) -> str:
        """On a full disk SQLite often names something else, such as an I/O error, because it cannot write its journal."""
        if "locked" in str(error):
            return texts.DATABASE_BUSY
        is_full = "full" in str(error) or getattr(error, "errno", None) == errno.ENOSPC
        return texts.DISK_FULL if is_full or shutil.disk_usage(self.store.root).free < FULL_BYTES else texts.NOT_STORED

    def _submit(self, run: Run) -> None:
        if run.order.kind == SUBMISSION:
            lab_result = run.result if run.is_stored else None  # Only a stored result is named, as in recovery.
            run.submitted = ending.submit(
                self.store, run.order.name, run.order.revision, run.order.settings, run.report, lab_result=lab_result
            )

    # The books

    def _close_usage(self, run: Run, *, succeeded: bool) -> None:
        if run.usage is not None:
            self._in_background(partial(close_usage, run.usage, run.clock.seconds(), succeeded=succeeded))

    @staticmethod
    def _in_background(close: Callable[[], None]) -> None:
        """The account database may be away for a while. Nobody waits for it."""

        def insist() -> None:
            for pause in (*USAGE_AGAIN_SECONDS, None):
                try:
                    close()
                    return
                except Exception as error:  # noqa: BLE001 - usage cannot change simulation outcomes
                    _LOG.warning("Lab usage: %s", type(error).__name__)
                if pause is not None:
                    time.sleep(pause)

        threading.Thread(target=insist, name="lab-usage", daemon=True).start()

    # Asking and changing

    def row(self, run: Run) -> dict:
        """The run as its row would say it, with the settings as text like there."""
        order = run.order
        return {"id": run.id, "owner": self.owner, "home": self.owner, "member": run.member.user_id if run.member else None,
                "usage": run.usage.job_id if run.usage else None, "kind": order.kind, "private": int(order.is_private),
                "on_server": int(self.on_server), "request": run.request, "revision": order.revision,
                "settings": json.dumps(order.settings), "profile": order.profile, "source": order.source, "created": run.created,
                "max_seconds": run.max_seconds, "own_limit": int(order.max_seconds is not None and not order.is_built_in),
                "ended": run.ended, "result": run.result, "submitted": run.submitted, "report_until": run.report_until,
                "reason": run.reason and json.dumps(run.reason), "stop_by": run.stop_by, **self._changing(run)}

    def _changing(self, run: Run) -> dict:
        """What changes while a run is open. `max_seconds` is not here: others raise it, and nobody writes a lower one."""
        with self._lock:
            order = self._turns.order() if run.state == "waiting" else []
            seconds, reached = run.clock.seconds(), None if run.order.is_built_in else run.reached
            return {"state": run.state, "ahead": order.index(run.turn) if run.turn in order else 0, "started": run.started,
                    "seconds": round(seconds, 1), "progress": reached and reached.share,
                    "reached": reached and json.dumps({"axis": reached.axis, "value": reached.value, "end": reached.end}),
                    "needs_seconds": texts.needs_seconds(reached, seconds)}

    def keep_row(self, run: Run) -> None:
        """Give a run a row, so that everybody finds it, also when this process is gone."""
        with run.row_lock:
            if run.has_row:
                return
            row = self.row(run)
            try:
                expired = rows.insert(self.store, run.order.name, row)
            except sqlite3.IntegrityError:
                self._give_way_to_double(run)
                return
            run.has_row = True
            if not run.is_open:
                self._keep_report(run)
        for directory in expired:
            ending.remove_files(directory)

    def _give_way_to_double(self, run: Run) -> None:
        """Another process got the same id and has the row. Its run is the one that everybody finds; this one goes."""
        with self._lock:
            run.is_double = True
            self._recent.pop(run.key, None)
            if not run.is_open or run.result is not None:
                return
            run.stop_by = run.stop_by or NOBODY
            never_began = run.started is None
            if never_began:
                self._leave(run)
        self._end(run, "stopped", self._why_stopped(run))
        if never_began:
            self._close_usage(run, succeeded=False)

    def keep_row_if_possible(self, run: Run) -> None:
        """As `keep_row`. Without its database this process still answers for the run."""
        self._guarded(run.order.name, partial(self.keep_row, run))

    def owns(self, name: str, run_id: str) -> bool:
        """Whether this process knows the state of a run without its database."""
        return (name, run_id) in self._open or (name, run_id) in self._ending

    def state_of(self, name: str, run_id: str) -> str | None:
        run = self._open.get((name, run_id))
        return run and run.state

    def _in_memory(self, name: str) -> dict[str, dict]:
        """The rows of this project's runs of which this process knows more than the database."""
        with self._lock:
            return {run.id: self.row(run) for run in (*self._ending.values(), *self._open.values()) if run.order.name == name}

    def find(self, name: str, run_id: str) -> dict | None:
        """The row of one run. One without a living owner is settled first."""
        key = name, run_id
        with self._lock:
            if (own := self._open.get(key) or self._ending.get(key)) is not None:
                return self.row(own)
            if key in self._recent:
                return self._recent[key][0]
        found = rows.read(self.store, name, "id = ?", (run_id,))
        if found and self._settle(name, found):
            found = rows.read(self.store, name, "id = ?", (run_id,))
        return found[0] if found else None

    def listed(self, name: str) -> list[dict]:
        """Open runs, and the newest of those that ended without a result in the last 24 hours. Newest first."""
        since = time.time() - rows.KEPT_SECONDS
        condition = f"{rows.OPEN} OR (result IS NULL AND ended > ? AND NOT (profile='legacy-passive' AND state='done'))"
        found = rows.read(self.store, name, condition, (since,))
        self._guarded(name, partial(self._remove_expired, name))
        if self._settle(name, found):
            found = rows.read(self.store, name, condition, (since,))
        merged = {row["id"]: row for row in found} | self._in_memory(name)
        shown = sorted((row for row in merged.values() if row["state"] in OPEN_STATES or row["result"] is None),
                        key=lambda row: row["created"], reverse=True)
        ended = [row["id"] for row in shown if row["state"] not in OPEN_STATES][rows.MAX_ENDED:]
        return [row for row in shown if row["id"] not in ended]

    def _remove_expired(self, name: str) -> None:
        for directory in rows.delete_expired(self.store, name):
            ending.remove_files(directory)

    def _settle(self, name: str, found: list[dict]) -> bool:
        """End the open ones of these rows that nobody looks after. Whether there were any."""
        abandoned = [row for row in found if row["state"] in OPEN_STATES and self._is_abandoned(name, row)]
        for row in abandoned:
            key = name, row["id"]
            with self._lock:
                if key in self._settling:
                    continue
                self._settling.add(key)
            try:
                ending.settle(self.store, name, row, self.owner, self._close_settled, partial(self._tries_later, key),
                              separate_workers=self.remote or self.offline)
                self._tried_since.pop(key, None)
            except ending.NotYet:
                pass
            except (sqlite3.Error, OSError, ValueError) as error:
                _LOG.warning("Lab run %s cannot be settled yet: %s", row["id"], type(error).__name__)
            finally:
                with self._lock:
                    self._settling.discard(key)
        return bool(abandoned)

    def _tries_later(self, key: tuple[str, str]) -> bool:
        """The fields do not take the files of a run now. A reader does not wait for that: the next one tries again."""
        now = time.monotonic()
        if now - self._tried_since.setdefault(key, now) < STORE_SECONDS:
            raise ending.NotYet
        return False

    def _is_abandoned(self, name: str, row: dict) -> bool:
        if row["owner"] == rows.QUEUE:
            return time.time() - row["created"] >= rows.KEPT_SECONDS
        if self._owner is None or row["owner"] != self._owner.id:
            return not rows.is_alive(self.store, row["owner"])
        with self._lock:
            return not any((name, row["id"]) in known for known in (self._open, self._ending, self._settling, self._starting))

    def report(self, name: str, row: dict) -> dict | None:
        """The report of a run that is done without a stored result, for as long as it is offered."""
        if row["state"] != "done" or (row["report_until"] or 0) <= time.time():
            return None
        key = name, row["id"]
        with self._lock:
            ending_run = self._ending.get(key)  # Its file may not be there yet.
            kept = ending_run.report if ending_run else self._recent.get(key, (None, None))[1]
        if kept is not None:
            return kept
        try:
            return ending.read_report(self.store, name, row)
        except FileNotFoundError:
            return None

    def stop(self, name: str, run_id: str, by: str = NOBODY) -> None:
        """Ask a run to stop. One of this process hears it with its next tick, any other within a second."""
        with self._lock:
            run = self._open.get((name, run_id))
            if run is not None:
                if run.result is not None:
                    return
                run.stop_by = run.stop_by or by
                never_began = run.started is None
                if never_began:
                    self._leave(run)
        if run is None:
            rows.ask_to_stop(self.store, name, run_id, by)
        elif never_began:
            self._end(run, "stopped", reason("STOPPED", texts.STOPPED_BEFORE))
            self._close_usage(run, succeeded=False)
        elif run.order.is_built_in:  # Its solver finishes its last seconds, and what it finds is dropped.
            self._end(run, "stopped", self._why_stopped(run))

    def raise_limits(self, name: str, project: float, run_id: str | None = None) -> None:
        """Give the open runs of this process their new limit at once."""
        with self._lock:
            for run in self._open.values():
                if run.order.name == name and run.max_seconds is not None and (run.id == run_id or run.order.max_seconds is None):
                    run.max_seconds = max(run.max_seconds, project)

    # The watcher

    def _watch(self) -> None:
        if self._watcher is None:
            self._watcher = threading.Thread(target=self._watch_until_idle, name="lab-runs", daemon=True)
            self._watcher.start()

    def _watch_until_idle(self) -> None:
        exchanged = time.monotonic()
        while True:
            time.sleep(WATCH_SECONDS)
            with self._lock:
                runs = list(self._open.values())
                if not runs and not self._ending:
                    self._watcher = None
                    return
                without_thread, self._without_thread = self._without_thread, []
            for run in without_thread:
                self._give_up(run)
                self._finish(run)
            for run in runs:
                if not run.has_row and (run.started is None or run.clock.seconds() >= ROW_AFTER_SECONDS):
                    self._guarded(run.order.name, partial(self.keep_row, run))
            if time.monotonic() - exchanged >= EXCHANGE_SECONDS:
                exchanged = time.monotonic()
                for name in sorted(self._projects):
                    self._guarded(name, partial(self._exchange, name))

    @staticmethod
    def _guarded(name: str, step: Callable[[], None]) -> None:
        try:
            step()
        except Exception as error:  # noqa: BLE001 - the watcher has to go on; the next second tries again
            _LOG.warning("Lab runs of %s: %s", name, type(error).__name__)

    def _exchange(self, name: str) -> None:
        """Write how far the runs are, and read what other processes ask of them."""
        with self._lock:
            ended = [run for run in self._ending.values() if run.order.name == name]
            present = {run.id: (run, self._changing(run)) for run in self._open.values() if run.order.name == name and run.has_row}
        for run in ended:
            with run.row_lock:
                self._write_end(run)
        with rows.existing(self.store, name, timeout=1) as db:
            if db is None:
                found, project = {}, None
            else:
                asked = f"SELECT id, stop_by, max_seconds FROM runs WHERE owner = ? AND {rows.OPEN}"
                found = {row["id"]: row for row in db.execute(asked, (self.owner,))}
                number = db.execute("SELECT max_seconds FROM project").fetchone()
                project = number and number["max_seconds"]
                for run_id in found.keys() & present.keys():
                    run, values = present[run_id]
                    if values != run.written:
                        # Only begin() crosses the durable start boundary, never a stale watcher snapshot.
                        condition = "1"
                        if self.offline:
                            condition = "started IS NULL" if values["started"] is None else "started IS NOT NULL"
                        if rows.change(db, run_id, self.owner, values, condition):
                            run.written = values
        if any(run_id not in present for run_id in found):
            self._settle(name, rows.read(self.store, name, f"owner = ? AND {rows.OPEN}", (self.owner,)))
        if project is not None:
            self.raise_limits(name, project)
        for run_id, (run, _) in present.items():
            if run_id not in found:
                if run.is_open:
                    self._vanish(run)
            else:
                self._obey(name, run, found[run_id])
        with self._lock:
            if not any(run.order.name == name for run in (*self._open.values(), *self._ending.values())):
                self._projects.discard(name)

    def _obey(self, name: str, run: Run, asked: sqlite3.Row) -> None:
        if asked["max_seconds"] is not None and run.max_seconds is not None:
            with self._lock:
                run.max_seconds = max(run.max_seconds, asked["max_seconds"])
        if asked["stop_by"] is not None and run.stop_by is None:
            self.stop(name, run.id, asked["stop_by"])
