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
        """Decide the end of a run whose emulator is gone. What is still read and written takes none of its time."""
        self._stop_clock()
        self.ending = self.ledger.settle(self.run_id, code, self.seconds()) or code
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
            self.ending = self.ledger.settle(self.run_id, code, self.seconds())

    def _due(self, asked: dict) -> str | None:
        if asked["stop_by"] is not None:
            return work.STOPPED
        return work.INTERRUPTED if self._turnstile.is_closing else self._wanted


class RunAllowance(Upkeep):
    """The allowance of a user's run. Its time counts while it works, not while it waits or makes room for others.

    Until an emulator has accepted the run, nobody knows how far it is and it cannot pause."""

    def __init__(self, ledger: Ledger, run: dict, turnstile: Turnstile, first_limit: float):
        super().__init__(ledger, run, turnstile, first_limit)
        self._is_accepted = False
        self._worked = 0.0
        self._works_since: float | None = None

    def tick(self, reached: Reached | None, can_pause: bool) -> bool:
        """See tracecad.sim.allowance.Allowance."""
        self.look()
        self._is_accepted = self._is_accepted or can_pause or reached is not None
        may_work = self._turnstile.may_work(can_pause)
        if (may_work and self._is_accepted) != self.works:
            self._worked, self._works_since = self.seconds(), None if self.works else time.monotonic()
        return may_work

    def look(self) -> None:
        """Raise Ended once the end of the run is decided. Also for the time after its emulator has ended."""
        if self.ending is not None:
            raise Ended(self.ending)

    def _stop_clock(self) -> None:
        self._worked, self._works_since = self.seconds(), None

    @property
    def works(self) -> bool:
        return self._works_since is not None

    def seconds(self) -> float:
        since = self._works_since
        return self._worked + (time.monotonic() - since if since is not None else 0.0)

    def _progress(self) -> dict:
        waits_for = self._turnstile.waits_for
        return {"state": "waiting" if waits_for else "running", "waits_for": waits_for,
                "seconds": self.seconds(), "reached_ns": self.reached_ns}

    def _pause_seconds(self) -> float:
        if not self.works or self.ending is not None:
            return EXCHANGE_SECONDS
        return max(LEAST_PAUSE_SECONDS, min(EXCHANGE_SECONDS, self._max_seconds - self.seconds()))

    def _due(self, asked: dict) -> str | None:
        if (code := super()._due(asked)) is not None:
            return code
        if self._live is not None and self._is_unattended():
            return work.UNATTENDED
        return work.LIMIT if self.seconds() >= self._max_seconds else None

    def _is_unattended(self) -> bool:
        session = self._live.session(self.run_id)
        return session is None or time.time() - session["last_poll"] > UNATTENDED_SECONDS


class Storage:
    """Watches the firmware storage of the project's owner and the disk of the server while a record grows."""

    def __init__(self, upkeep: Upkeep, projects: Callable[[], tuple[str, ...] | None], retained_bytes: Callable[[str], int]):
        self._upkeep, self._projects, self._retained_bytes = upkeep, projects, retained_bytes
        self._names: Iterable[str] = ()
        self._sizes: dict[str, int] = {}
        self._written = 0
        self._is_over = threading.Event()
        self._thread = threading.Thread(target=self._watch, name=f"firmware-storage-{upkeep.run_id[:8]}", daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_error) -> None:
        self._is_over.set()

    def add(self, size: int) -> None:
        """Before a batch is written. Raises Ended when the disk has no room for it."""
        self._written += size
        if self._written > SMALL_RECORD_BYTES and shutil.disk_usage(self._upkeep.ledger.root).free < DISK_RESERVE_BYTES:
            raise Ended("DISK")

    def _watch(self) -> None:
        measured = 0
        while not self._is_over.wait(STORAGE_SECONDS):
            if self._written == measured:
                continue
            measured = self._written
            if self._is_full():
                self._upkeep.end("STORAGE")

    def _is_full(self) -> bool:
        # A list that no longer names the project has just been replaced or lost. The last one still counts.
        self._names = self._projects() or self._names
        for name in self._names:
            try:
                self._sizes[name] = self._retained_bytes(name)
            except (sqlite3.Error, OSError) as error:
                _LOG.warning("%s: %s", name, type(error).__name__)
        return sum(self._sizes.get(name, 0) for name in self._names) >= FIRMWARE_BUDGET_BYTES
