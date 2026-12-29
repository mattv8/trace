"""What one firmware run may use and how it is told to end. Nothing here holds up its emulator: the ledger is asked by a
thread of its own, and the storage of the owner by another one."""

import logging
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from typing import Protocol

from tracecad.firmware import work
from tracecad.firmware.ledger import Ledger
from tracecad.firmware.live import UNATTENDED_SECONDS, LiveStore
from tracecad.firmware.owners import FIRMWARE_BUDGET_BYTES
from tracecad.firmware.scheduler import WaitsFor
from tracecad.sim.allowance import Ended, Reached

_LOG = logging.getLogger(__name__)
EXCHANGE_SECONDS = 1.0
LEAST_PAUSE_SECONDS = 0.05
STORAGE_SECONDS = 5.0
DISK_RESERVE_BYTES = 1024 * 1024 * 1024
SMALL_RECORD_BYTES = 5 * 1024 * 1024  # What the admission of a run has reserved.


class Turnstile(Protocol):
    """The side of the scheduler that one run sees."""

    waits_for: WaitsFor | None
    is_closing: bool  # The worker ends, and its runs with it.

    def may_work(self, can_pause: bool) -> bool: ...

    def stands_still(self) -> None:
        """The emulator has confirmed that it paused, and does not work until `may_work` answers True again."""

    def give_back(self) -> None:
        """The emulator is free again. A second call does nothing."""


class Upkeep:
    """Once a second: writes how far a run is and reads what others ask for, until the run is recorded."""

    def __init__(self, ledger: Ledger, run: dict, turnstile: Turnstile, first_limit: float | None = None):
        self.ledger, self.run_id = ledger, run["id"]
        self._turnstile = turnstile
        self.reached_ns: int | None = None  # The record is complete up to here.
        self.ending: str | None = None  # Decided, and the run has to end.
        self._wanted: str | None = None
        self._live = LiveStore(ledger.root) if run["kind"] == "live" else None
        self._first_limit = first_limit
        self._max_seconds: float | None = first_limit
        self._is_over = threading.Event()
        self._something_to_do = threading.Event()
        self._thread = threading.Thread(target=self._keep_up, name=f"firmware-upkeep-{self.run_id[:8]}", daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_error) -> None:
        self._is_over.set()
        self._something_to_do.set()
        self._thread.join()

    def end(self, code: str) -> None:
        """Ask for an end. What counts is decided in the ledger, where a Stop may have come first."""
        self._wanted = self._wanted or code
        self._something_to_do.set()

    def seconds(self) -> float:
        return 0.0

    def _stop_clock(self) -> None:
        """Evidence has its clock in the back end."""

    def settle(self, code: str) -> str:
        """Decide the end of a run whose emulator is gone. What is still read and written takes none of its time.

        A run that gets more time in this moment has no emulator to go on with, so it ends as an error."""
        self._stop_clock()
        self.ending = (self.ledger.settle(self.run_id, code, self.seconds())
                       or self.ledger.settle(self.run_id, work.CRASHED, self.seconds()))
        return self.ending

    def write_progress(self) -> dict:
        return self.ledger.exchange(self.run_id, max_seconds=self._first_limit, **self._progress())

    def _progress(self) -> dict:
        return {"state": "running", "waits_for": None}

    def _keep_up(self) -> None:
        while not self._is_over.is_set():
            try:
                self._exchange()
            except KeyError:
                return  # The run was removed with its project.
            except (sqlite3.Error, OSError) as error:
                _LOG.warning("Firmware run %s: %s", self.run_id, type(error).__name__)
            self._something_to_do.wait(self._pause_seconds())
            self._something_to_do.clear()

    def _pause_seconds(self) -> float:
        return EXCHANGE_SECONDS

    def _exchange(self) -> None:
        asked = self.write_progress()
        self._max_seconds = asked["max_seconds"]
        code = asked["ending"] or self._due(asked)
        if code is not None and self.ending is None:
            self._decide(code)

    def _decide(self, code: str) -> None:
        self.ending = self.ledger.settle(self.run_id, code, self.seconds())

    def _due(self, asked: dict) -> str | None:
        if asked["stop_by"] is not None:
            return work.STOPPED
        return work.INTERRUPTED if self._turnstile.is_closing else self._wanted


class RunAllowance(Upkeep):
    """The allowance of a user's run, beyond tracecad.sim.allowance.Allowance with what only an emulator can say.

    Its time counts from its acceptance to the end of its emulator, but not while it makes room for others. `when_ended` is
    called at that end, before the emulator is cleared away."""

    def __init__(self, ledger: Ledger, run: dict, turnstile: Turnstile, saved_limit: Callable[[], float],
                 when_ended: Callable[[], None]):
        super().__init__(ledger, run, turnstile, saved_limit())
        self._saved_limit = saved_limit
        self._when_ended = when_ended
        self.works = False  # It is accepted and may work.
        self._may_work = True  # As the last tick said.
        self._is_accepted = False
        self._awaits_start = False
        self._is_overdue = False
        self.engine = ""  # What accepted it.
        self._has_ended = False
        self._deciding = threading.Lock()  # The end of the emulator against an end that somebody else decides.
        self._clock: tuple[float, float | None] = 0.0, None  # Seconds before, and since when it works. Two threads read it.

    def launched(self) -> None:
        """A local emulator was asked for. Its time counts, but until `accepted` nobody knows whether it starts at all."""
        self._awaits_start = True
        self._run_clock(True)

    def accepted(self, engine: str = "") -> None:
        """An emulator has taken the run."""
        self.engine = engine
        self._awaits_start = False
        self._is_accepted = True
        self._let_work()

    def tick(self, _reached: Reached | None, can_pause: bool) -> bool:
        """Whether the emulator may work. Raises Ended once the end of the run is decided.

        LIMIT is not decided yet if the emulator may never have started: the back end finds that out."""
        self.look()
        if self._is_overdue and self._awaits_start:
            raise Ended(work.LIMIT)
        self._may_work = self._turnstile.may_work(can_pause)
        self._let_work()
        return self._may_work

    def _let_work(self) -> None:
        self.works = self._may_work and self._is_accepted
        if self._may_work and (self._is_accepted or self._awaits_start):
            self._run_clock(True)

    def stands_still(self) -> None:
        """The emulator has confirmed the pause that the last tick asked for. Until then its time goes on."""
        self._run_clock(False)
        self._turnstile.stands_still()

    def emulator_ended(self) -> None:
        """From here on only Stop ends the run: what is left to read and to check takes none of its time."""
        with self._deciding:
            self._has_ended = True
            self._run_clock(False)
        self._when_ended()

    def _decide(self, code: str) -> None:
        with self._deciding:
            if not self._has_ended or code in (work.STOPPED, work.INTERRUPTED):
                super()._decide(code)

    def look(self) -> None:
        """Raise Ended once the end of the run is decided. Also for the time after its emulator has ended."""
        if self.ending is not None:
            self._stop_clock()  # Stopping and clearing away its emulator takes none of its time.
            raise Ended(self.ending)

    def _run_clock(self, runs: bool) -> None:
        if runs != (self._clock[1] is not None):
            self._clock = self.seconds(), time.monotonic() if runs else None

    def _stop_clock(self) -> None:
        self._run_clock(False)

    def seconds(self) -> float:
        before, since = self._clock
        return before + (time.monotonic() - since if since is not None else 0.0)

    def _progress(self) -> dict:
        waits_for = self._turnstile.waits_for
        return {"state": "waiting" if waits_for else "running", "waits_for": waits_for,
                "seconds": self.seconds(), "reached_ns": self.reached_ns}

    def _pause_seconds(self) -> float:
        if self._clock[1] is None or self.ending is not None:
            return EXCHANGE_SECONDS
        return max(LEAST_PAUSE_SECONDS, min(EXCHANGE_SECONDS, self._max_seconds - self.seconds()))

    def _due(self, asked: dict) -> str | None:
        if (code := super()._due(asked)) is not None:
            return code
        if self._live is not None and self._is_unattended():
            return work.UNATTENDED
        self._is_overdue = self.seconds() >= self._max_seconds and not self._gets_saved_limit()
        return work.LIMIT if self._is_overdue and not self._awaits_start else None

    def _gets_saved_limit(self) -> bool:
        """The project's number may be higher than what reached this run: its server died, or the run was just admitted."""
        try:
            saved = self._saved_limit()
        except sqlite3.Error as error:
            _LOG.warning("Firmware run %s: %s", self.run_id, type(error).__name__)
            return False
        if saved <= self._max_seconds:
            return False
        self.ledger.raise_open(saved, self.run_id)
        self._max_seconds = saved
        return True

    def _is_unattended(self) -> bool:
        session = self._live.session(self.run_id)
        return session is None or time.time() - session["last_poll"] > UNATTENDED_SECONDS


class Storage:
    """Watches the firmware storage of the project's owner and the disk of the server while a record grows."""

    def __init__(self, upkeep: Upkeep, projects: Callable[[], tuple[str, ...] | None],
                 retained_usage: Callable[[str], tuple[int, dict[tuple[int, int], int]]]):
        self._upkeep, self._projects, self._retained_usage = upkeep, projects, retained_usage
        self._names: Iterable[str] = ()
        self._sizes: dict[str, tuple[int, dict[tuple[int, int], int]]] = {}
        self._written = 0
        self._is_over = threading.Event()
        self._thread = threading.Thread(target=self._watch, name=f"firmware-storage-{upkeep.run_id[:8]}", daemon=True)

    def __enter__(self):
        self._read_names()  # The list may be lost before the first look.
        self._thread.start()
        return self

    def __exit__(self, *_error) -> None:
        self._is_over.set()

    def add(self, size: int) -> None:
        """A batch is in the ledger, where the next look finds it."""
        self._written += size

    def check_disk(self, size: int, output_bytes: int) -> None:
        """Before a batch is written, and while the emulator writes output that leaves nothing to record. Raises Ended when
        the disk has no room for more."""
        used = max(self._written + size, output_bytes)
        if used > SMALL_RECORD_BYTES and shutil.disk_usage(self._upkeep.ledger.root).free < DISK_RESERVE_BYTES:
            raise Ended("DISK")

    def _watch(self) -> None:
        measured = 0
        while not self._is_over.wait(STORAGE_SECONDS):
            if self._written == measured:
                continue
            measured = self._written
            if self._is_full():
                self._upkeep.end("STORAGE")

    def _read_names(self) -> None:
        # A list that no longer names the project has just been replaced or lost. The last one still counts.
        self._names = self._projects() or self._names

    def _is_full(self) -> bool:
        self._read_names()
        for name in self._names:
            try:
                self._sizes[name] = self._retained_usage(name)
            except (sqlite3.Error, OSError) as error:
                _LOG.warning("%s: %s", name, type(error).__name__)
        total = 0
        inodes = {}
        for name in self._names:
            size, files = self._sizes.get(name, (0, {}))
            total += size
            inodes.update(files)
        return total + sum(inodes.values()) >= FIRMWARE_BUDGET_BYTES
