"""Serves the firmware queues of all projects with several emulators at once.

Whatever can hang has a thread of its own: every emulator, every run, and one look at a project at a time. So one locked
project or one dead emulator holds up neither the others nor the worker's sign of life.
"""

import argparse
import fcntl
import logging
import os
import re
import signal
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from tracecad.firmware import execution, owners, presence
from tracecad.firmware.emulator_service import BINARY, C6, EMULATOR, remove_entry
from tracecad.firmware.execution import Interlock, Place
from tracecad.firmware.inventory import target_emulator
from tracecad.firmware.ledger import QUEUED_LIMIT_SECONDS, Ledger
from tracecad.firmware.pins import SCRIPTED_PROFILES
from tracecad.firmware.runner import (
    CLAIM_SECONDS,
    ProjectLocked,
    run_one,
    staging_guard,
    store_label,
)
from tracecad.firmware.scheduler import (
    SHORT_NS,
    Job,
    Kind,
    Scheduler,
    WaitsFor,
    takes_turns_with_impedance,
)
from tracecad.firmware.seats import Reception
from tracecad.firmware.service import profile_presence_root
from tracecad.logs import configure_logging
from tracecad.sim.host import machine_cores
from tracecad.store import SLUG, Store

logger = logging.getLogger("tracecad.firmware.worker")
RECONCILE_SECONDS = 60
STEP_SECONDS = 0.25
LOOK_SECONDS = 1.0  # Between two looks at the queue of a project.
SEEN_SECONDS = 60.0
LATE_SECONDS = 0.5  # A project whose look takes longer may be locked, and gets no emulator meanwhile.
SEARCH_SECONDS = 0.5  # Between two questions to an emulator that does not answer yet.
CONFIRM_SECONDS = 10.0
CLOSING_SECONDS = 8.0
LOOKING_THREADS = 16
RECONCILING_THREADS = 4


def _project_names(store: Store):
    projects = store.root / "projects"
    if projects.is_dir():
        for path in sorted(projects.iterdir(), key=lambda item: item.name):
            if path.is_dir() and SLUG.fullmatch(path.name) and (path / "head.json").is_file():
                yield path.name


def _ledger_root(store: Store, name: str) -> Path | None:
    root = store.evidence_dir(name).parent / "firmware-lab"
    return root if (root / "ledger.sqlite3").is_file() else None


def _reap_project(name: str, root: Path, reap: Callable[[str], bool]) -> set[str]:
    """Reap runs whose marker lock is free, then expire runs whose worker is gone.

    Return every run that still has a marker here.
    """
    ledger, live, present = Ledger(root), set(), set()
    with staging_guard(root), execution.open_directory(root) as root_descriptor:
        for entry in os.listdir(root_descriptor):
            match = re.fullmatch(r"trace-firmware-([0-9a-f]{32})", entry)
            if not match:
                continue
            run_id = match.group(1)
            present.add(run_id)
            try:
                descriptor = execution.open_child(root_descriptor, entry)
            except Exception as error:  # noqa: BLE001 - isolate each staging item
                live.add(run_id)
                logger.warning("%s: %s", name, type(error).__name__)
                continue
            try:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    live.add(run_id)
                    continue
                if not reap(run_id):
                    continue
                ledger.abandon(run_id)
                remove_entry(root_descriptor, entry)
                present.discard(run_id)
            except Exception as error:  # noqa: BLE001 - isolate each staging item
                live.add(run_id)
                logger.warning("%s: %s", name, type(error).__name__)
            finally:
                os.close(descriptor)
        ledger.expire(live)
        ledger.expire_queued(QUEUED_LIMIT_SECONDS)
    while ledger.purge():
        pass
    return present


def reconcile(store: Store, backends) -> None:
    """Reap every project's stale runs; then, when every project was inspected, the back ends' orphans."""
    # Listed before the markers are read: a run that starts meanwhile is then never taken for an orphan.
    containers = [(backend, backend.containers()) for backend in backends]

    def reap(run_id: str) -> bool:
        reaped = [backend.reap(run_id) for backend in backends]
        return all(reaped)

    def inspect(name: str) -> set[str] | None:
        try:
            root = _ledger_root(store, name)
            return _reap_project(name, root, reap) if root else set()
        except Exception as error:  # noqa: BLE001 - isolate projects
            logger.warning("%s: %s", name, type(error).__name__)
            return None

    with ThreadPoolExecutor(RECONCILING_THREADS, thread_name_prefix="firmware-reconcile") as pool:
        inspected = list(pool.map(inspect, _project_names(store)))
    if None not in inspected:
        for backend, known in containers:
            backend.reap_orphans(known, frozenset().union(*inspected))


class _Readiness:
    """Holds the sign of life while an emulator is ready or works, and through the restart of the only one after a run.

    The grace counts from the first failed check after a success, so a long run does not use it up.
    """

    grace_seconds = 30

    def __init__(self, lease: presence.Lease):
        self.lease = lease
        self.failing_since = None

    def check(self, is_serving: bool) -> None:
        now = time.monotonic()
        if is_serving:
            self.lease.hold()
            self.failing_since = None
            return
        if self.failing_since is None:
            self.failing_since = now
        if now - self.failing_since >= self.grace_seconds:
            self.lease.release()


class _StoreLock:
    """Kept by the one worker of its origin that serves the store. Local and hosted runs do not wait for each other's worker."""

    def __init__(self, root: Path, origin: str):
        self._path = root / "firmware-workers" / f"worker-{origin}.lock"
        self._descriptor: int | None = None

    def take(self) -> bool:
        """Whether this worker has it. Never waits."""
        if self._descriptor is None:
            self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = os.open(self._path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                os.close(descriptor)
                if isinstance(error, BlockingIOError):
                    return False
                raise
            self._descriptor = descriptor
        return True

    def release(self) -> None:
        if self._descriptor is not None:
            os.close(self._descriptor)
            self._descriptor = None


class _C6Probe:
    """Places sharing one Docker backend need only one verifier container per heartbeat.

    This result is for discovery. The runner still checks the selected backend before each scripted run.
    """

    def __init__(self, backend, interval: float, profile: str = C6):
        self.backend = backend
        self.profile = profile
        self._interval = interval
        self._lock = threading.Lock()
        self._next = float("-inf")
        self._ready = False

    def answers(self) -> bool:
        with self._lock:
            if time.monotonic() >= self._next:
                try:
                    self._ready = self.backend.ready(profile=self.profile) is True
                except Exception:  # noqa: BLE001 - a classic worker can still serve classic runs
                    self._ready = False
                self._next = time.monotonic() + self._interval
            return self._ready


class Emulator:
    """One place and its back end. A thread asks whether it answers, whenever no run of this worker uses it."""

    def __init__(self, place: Place, backend, probes: dict[str, _C6Probe]):
        self.place, self.backend = place, backend
        self._probes = probes
        self._profiles_ready = dict.fromkeys(SCRIPTED_PROFILES, False)
        self.is_ready = False  # As it was when it was last asked, also while a run uses it.
        self.is_used = False
        self._asking = threading.Lock()

    @property
    def c6_ready(self) -> bool:
        return self.profile_ready(C6)

    @c6_ready.setter
    def c6_ready(self, ready: bool) -> None:
        self._profiles_ready[C6] = ready

    def profile_ready(self, profile: str) -> bool:
        return self._profiles_ready.get(profile, False)

    def watch(self, closing: threading.Event) -> None:
        while not closing.wait(CONFIRM_SECONDS if (self.is_ready or any(self.profile_ready(p) for p in SCRIPTED_PROFILES)) and not self.is_used else SEARCH_SECONDS):
            if not self.is_used:
                self.answers()

    def answers(self, *, classic_only: bool = False) -> bool:
        with self._asking:
            try:
                self.is_ready = self.backend.ready() is True
            except Exception:  # noqa: BLE001 - a dead back end is not a worker error
                self.is_ready = False
            if not classic_only:
                for profile, probe in self._probes.items():
                    self._profiles_ready[profile] = probe.answers()
            return self.is_ready

    def release(self) -> None:
        """After a run. The emulator restarts, so it has to answer again before the next one."""
        self.is_ready = self.is_used = False
        self._profiles_ready = dict.fromkeys(SCRIPTED_PROFILES, False)


class _Entry:
    """One queued or running run of the worker, and what the run itself sees of the scheduler."""

    def __init__(self, worker: "Serving", name: str, row: dict):
        self.worker, self.name, self.id = worker, name, row["id"]
        self.profile = target_emulator(row["target"])
        self.job = _job_of(row)
        self.written: tuple | None = None
        self.writing = threading.Lock()  # Held while the ledger is told why the run waits, so that it is not claimed meanwhile.

    @property
    def waits_for(self) -> WaitsFor | None:
        return self.job.waits_for

    @property
    def is_closing(self) -> bool:
        return self.worker.closing.is_set()

    def may_work(self, can_pause: bool) -> bool:
        with self.worker.lock:
            return self.worker.scheduler.may_work(self.job, time.monotonic(), can_pause=can_pause)

    def waits_no_more(self) -> None:
        """From now on nobody writes that the run waits. Raises ProjectLocked if somebody still does."""
        if not self.writing.acquire(timeout=CLAIM_SECONDS):
            raise ProjectLocked
        self.writing.release()

    def stands_still(self) -> None:
        with self.worker.lock:
            self.worker.scheduler.stands_still(self.job)

    def give_back(self) -> None:
        self.worker.give_back(self)


def _job_of(row: dict) -> Job:
    work = row["work"] or {}
    return Job(work.get("member"), _kind_of(row), row["submitted"] or 0.0, source=work.get("source") or "page")


def _kind_of(row: dict) -> Kind:
    if row["kind"] in (Kind.LIVE, Kind.QUALIFICATION):
        return Kind(row["kind"])
    if row["kind"] == "experiment" and {"network", "coupled"} & row["scenario"].keys():
        # Like a live view, a guest exchanging feedback cannot acknowledge a scheduler pause.
        return Kind.LIVE
    return Kind.SHORT if row["scenario"]["end_ns"] <= SHORT_NS else Kind.LONG


class Serving:
    """The worker: looks at the queues, gives runs their emulators, and gives each run a thread."""

    def __init__(self, store: Store, origin: str, backends: Mapping[Place, object], lease: presence.Lease, cores: int,
                 reception: Reception | None = None):
        self.store, self.origin = store, origin
        self.lock = threading.RLock()
        self.closing = threading.Event()
        places = tuple(backends.values())
        probes = {backend: {profile: _C6Probe(backend, CONFIRM_SECONDS if places.count(backend) > 1 else 0, profile)
                            for profile in SCRIPTED_PROFILES}
                  for backend in set(places)}
        self.emulators = {place: Emulator(place, backend, probes[backend]) for place, backend in backends.items()}
        interlock = Interlock(store.root, takes_turns_with_impedance(tuple(backends), cores))
        self.scheduler = Scheduler(tuple(backends), cores, interlock)
        self._store_lock = _StoreLock(store.root, origin)
        self._is_first = self._stands_by = False
        self._readiness = _Readiness(lease)
        self._profile_readiness = {profile: _Readiness(presence.Lease(profile_presence_root(store.root, profile), origin, len(backends)))
                                   for profile in SCRIPTED_PROFILES}
        self._c6 = self._profile_readiness[C6]
        self._reception = reception  # Where emulators get their seats, if they have any.
        self._entries: dict[tuple[str, str], _Entry] = {}  # All that are queued in a project that answers, or run.
        self._runs: set[threading.Thread] = set()
        self._looks: dict[str, tuple[float, Future]] = {}
        self._marked_seen: dict[str, float] = {}
        self._names: set[str] = set()
        self._next_names = 0.0
        self._ledgers: dict[Path, Ledger] = {}
        self._looking = ThreadPoolExecutor(LOOKING_THREADS, thread_name_prefix="firmware-look")
        self._reconciling: threading.Thread | None = None
        self._next_reconcile = 0.0

    def _has_store(self) -> bool:
        """Whether this is the one worker of its origin here. Another one stands by, whatever its own emulators answer: two
        would not know of each other's runs. Hosted workers of older versions only have the lock of the first emulator."""
        if not self._is_first:
            emulators = list(self.emulators.values())
            has_store = self._store_lock.take() and emulators[0].backend.hold()
            if has_store:
                for readiness in self._profile_readiness.values():
                    readiness.lease.remove_stale()
                if self._reception:
                    self._reception.open()
                self._is_first = True
                for emulator in emulators:
                    threading.Thread(target=emulator.watch, args=(self.closing,), name=f"firmware-{emulator.place.name}", daemon=True).start()
            elif not self._stands_by:
                self._stands_by = True
                logger.info("another worker serves the %s runs of this store; standing by", self.origin)
        return self._is_first

    def step(self) -> None:
        if not self._has_store():
            return
        if self._reception and not self._reception.is_alive():
            raise RuntimeError("no emulator can get a seat any more")
        now = time.monotonic()
        self._reconcile(now)
        self._readiness.check(any(emulator.is_ready for emulator in self.emulators.values()))
        for profile, readiness in self._profile_readiness.items():
            readiness.check(any(emulator.profile_ready(profile) for emulator in self.emulators.values()))
        if not (self._readiness.lease.held or any(r.lease.held for r in self._profile_readiness.values())):
            return
        self._look(now)
        with self.lock:
            begun = self.scheduler.update(self._ready_places(), now)
            for entry in [entry for entry in self._entries.values() if entry.job in begun]:
                self._begin(entry)

    def _ready_places(self) -> set[Place]:
        """Reserve compatible places before taking a turn or pausing another run for a qualification."""
        profiles = {}
        for profile in (EMULATOR, *SCRIPTED_PROFILES):
            def supports(emulator, candidate):
                return emulator.is_ready if candidate == EMULATOR else emulator.profile_ready(candidate)

            eligible = [place for place, emulator in self.emulators.items() if supports(emulator, profile)]
            profiles[profile] = tuple(sorted(eligible, key=lambda place: sum(
                supports(self.emulators[place], other) for other in (EMULATOR, *SCRIPTED_PROFILES)
            )))
        for entry in list(self._entries.values()):
            job = entry.job
            if job.has_begun:
                continue
            job.eligible = profiles.get(entry.profile, ())
            if job.place is not None and job.place not in job.eligible:
                # The next queue read will re-enter it. Release its turn and any interlock now.
                self._leave(entry)
        return {place for place, emulator in self.emulators.items() if not emulator.is_used}

    def close(self) -> None:
        """End all runs and wait until they are recorded, but not for long: the next worker finds what is left."""
        self.closing.set()
        for readiness in self._profile_readiness.values():
            readiness.lease.release()
        until = time.monotonic() + CLOSING_SECONDS
        for thread in list(self._runs):
            thread.join(max(0.0, until - time.monotonic()))
        if self._reception:
            self._reception.close()  # While the store is still ours, so that nothing of the next worker is removed.
        if not self._runs:
            self._store_lock.release()

    def _reconcile(self, now: float) -> None:
        if now >= self._next_reconcile and not (self._reconciling and self._reconciling.is_alive()):
            self._next_reconcile = now + RECONCILE_SECONDS
            backends = list(dict.fromkeys(emulator.backend for emulator in self.emulators.values()))
            self._reconciling = threading.Thread(target=reconcile, args=(self.store, backends), name="firmware-reconcile", daemon=True)
            self._reconciling.start()

    # The queues

    def _look(self, now: float) -> None:
        """Take over what the last looks have found, and look again where it is time."""
        if now >= self._next_names:
            self._names, self._next_names = set(_project_names(self.store)), now + LOOK_SECONDS
        names = self._names
        for name in names | set(self._looks):
            asked, look = self._looks.get(name, (float("-inf"), None))
            if look is not None and not look.done():
                if now - asked > LATE_SECONDS:
                    self._withdraw(name, set())
                continue
            if look is not None and now - asked < LOOK_SECONDS:
                continue
            if name not in names:
                self._looks.pop(name)
                self._withdraw(name, set())
                continue
            self._looks[name] = now, self._looking.submit(self._read_queue, name)

    def _read_queue(self, name: str) -> None:
        try:
            root = _ledger_root(self.store, name)
            if root is None:
                return
            if root not in self._ledgers:
                self._ledgers[root] = Ledger(root)
            ledger = self._ledgers[root]
            rows = [row for row in ledger.queued(self.origin) if self._may_begin(row)]
            self._write_waiting(name, ledger, rows)
            self._mark_seen(name, ledger, rows)
            if rows:
                with staging_guard(root, CLAIM_SECONDS):
                    pass  # None of them could be claimed now, and each would keep an emulator from other projects.
            self._withdraw(name, {row["id"] for row in rows})
            self._enter(name, rows)
        except Exception as error:  # noqa: BLE001 - isolate projects without exposing diagnostics
            self._withdraw(name, set())
            logger.warning("%s: %s", name, type(error).__name__)

    def _may_begin(self, row: dict) -> bool:
        """A run with a budget waits until the server has said who owns the project."""
        return self.origin == "local" or row["kind"] == Kind.QUALIFICATION or owners.is_ready(self.store.root)

    def _write_waiting(self, name: str, ledger: Ledger, rows: list[dict]) -> None:
        """Say why runs wait."""
        for row in rows:
            entry = self._entries.get((name, row["id"])) or _Entry(self, name, row)
            with entry.writing:
                why = entry.job.waits_for, entry.job.ahead
                if not entry.job.has_begun and why != entry.written:
                    ledger.exchange(row["id"], state="waiting", waits_for=why[0] or WaitsFor.EMULATOR, ahead=why[1])
                    entry.written = why

    def _mark_seen(self, name: str, ledger: Ledger, rows: list[dict]) -> None:
        """A run ends after a day in which no worker has seen it. The first one is marked at every look: that shows a locked
        ledger before one of its runs gets an emulator."""
        now = time.monotonic()
        is_due = now - self._marked_seen.get(name, float("-inf")) >= SEEN_SECONDS
        seen = [row["id"] for row in (rows if is_due else rows[:1])]
        if seen:
            ledger.mark_seen(seen)
        if is_due and rows:
            self._marked_seen[name] = now

    def _enter(self, name: str, rows: list[dict]) -> None:
        with self.lock:
            for row in rows:
                if (name, row["id"]) not in self._entries:
                    entry = self._entries[name, row["id"]] = _Entry(self, name, row)
                    self.scheduler.enter(entry.job)

    def _withdraw(self, name: str, queued: set[str]) -> None:
        """Take the runs of a project out of the queue that are not queued any more, or cannot be claimed."""
        with self.lock:
            for key, entry in list(self._entries.items()):
                if key[0] == name and entry.id not in queued and not entry.job.has_begun:
                    self._leave(entry)

    # Runs

    def _begin(self, entry: _Entry) -> None:
        self.emulators[entry.job.place].is_used = True
        thread = threading.Thread(target=self._serve, args=(entry,), name=f"firmware-run-{entry.id[:8]}", daemon=True)
        self._runs.add(thread)
        try:
            thread.start()
        except RuntimeError as error:
            logger.error("no thread for a firmware run: %s", error)
            self._runs.discard(thread)
            self.give_back(entry)

    def _serve(self, entry: _Entry) -> None:
        emulator = self.emulators[entry.job.place]
        try:
            # The runner verifies the C6 binary and ROM immediately before staging.
            ready = emulator.profile_ready(entry.profile) if entry.profile in SCRIPTED_PROFILES else emulator.answers(classic_only=True)
            if ready:
                entry.waits_no_more()
                ledger = self._ledgers[_ledger_root(self.store, entry.name)]
                run_one(self.store, entry.name, self.origin, emulator.backend, entry, entry.id, ledger)
        except ProjectLocked:
            logger.info("%s: locked, its runs wait", entry.name)
            self._put_back(entry)
        except Exception as error:  # noqa: BLE001 - isolate projects without exposing diagnostics
            logger.warning("%s: %s", entry.name, type(error).__name__)
        finally:
            self.give_back(entry)
            self._runs.discard(threading.current_thread())

    def _put_back(self, entry: _Entry) -> None:
        """Nobody used its emulator, so the next one may have it at once. The project's other runs leave the queue, too, and
        come back with this one, or they would overtake it."""
        with self.lock:
            self.emulators[entry.job.place].is_used = False
            self._leave(entry)
            self._withdraw(entry.name, set())

    def give_back(self, entry: _Entry) -> None:
        with self.lock:
            if self._entries.get((entry.name, entry.id)) is entry:
                self.emulators[entry.job.place].release()
                self._leave(entry)

    def _leave(self, entry: _Entry) -> None:
        del self._entries[entry.name, entry.id]
        self.scheduler.leave(entry.job)
        if entry.job.interlock is not None:
            os.close(entry.job.interlock)


def _terminate(_signum, _frame):
    raise SystemExit(0)


def _backends(store: Store, backend: str, image: str | None) -> dict[Place, object]:
    if backend == "service":
        return {place: execution.service_backend(place, BINARY, store.root) for place in execution.service_places()}
    return dict.fromkeys(execution.local_places(), execution.DockerBackend(image, store_label(store.root)))


def _reception_for(places: tuple[Place, ...]) -> Reception | None:
    return Reception(places[0].folder, len(places)) if places[0].seat else None


def work(store: Store, *, origin: str, backend: str, image: str | None = None) -> None:
    signal.signal(signal.SIGTERM, _terminate)
    backends = _backends(store, backend, image)
    if not backends:
        while True:
            time.sleep(STEP_SECONDS)
    lease = presence.Lease(store.root, origin, len(backends))
    experiments = presence.Lease(store.root, "experiments", len(backends))
    lease.remove_stale()
    serving = Serving(store, origin, backends, lease, machine_cores(), _reception_for(tuple(backends)))
    try:
        while True:
            try:
                serving.step()
                if backend == "service" and origin == "hosted":
                    if lease.held:
                        experiments.hold()
                    else:
                        experiments.release()
            except OSError as error:  # Of the disk, for a moment. The runs go on.
                logger.warning("%s", type(error).__name__)
            time.sleep(STEP_SECONDS)
    finally:
        experiments.release()
        lease.release()
        serving.close()


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser()
    parser.add_argument("--origin", required=True, choices=("local", "hosted"))
    parser.add_argument("--backend", choices=("docker", "service"), default="docker")
    parser.add_argument("--image")
    args = parser.parse_args()
    if (args.backend == "docker") != (args.image is not None):
        parser.error("--image is used with the docker backend only")
    store = Store(Path(os.environ.get("TRACE_HOME", ".trace")).resolve())
    work(store, origin=args.origin, backend=args.backend, image=args.image)


if __name__ == "__main__":
    main()
