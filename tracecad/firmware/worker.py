"""Polling worker for existing project firmware queues."""

import argparse
import fcntl
import logging
import os
import re
import signal
import time
from pathlib import Path

from tracecad.firmware import execution, presence
from tracecad.firmware.emulator_service import remove_entry
from tracecad.firmware.ledger import QUEUED_LIMIT_SECONDS, Ledger
from tracecad.firmware.runner import run_one, staging_guard, store_label
from tracecad.logs import configure_logging
from tracecad.store import SLUG, Store

logger = logging.getLogger("tracecad.firmware.worker")
RECONCILE_SECONDS = 60


def _project_names(store: Store):
    projects = store.root / "projects"
    if projects.is_dir():
        for path in sorted(projects.iterdir(), key=lambda item: item.name):
            if path.is_dir() and SLUG.fullmatch(path.name) and (path / "head.json").is_file():
                yield path.name


def poll(store: Store, origin: str, backend, after: str | None = None) -> str | None:
    """Serve one run: from the first project after `after` in turn that has one. Return that project's name."""
    names = list(_project_names(store))
    if after in names:
        turn = names.index(after) + 1
        names = names[turn:] + names[:turn]
    for name in names:
        try:
            if (store.evidence_dir(name).parent / "firmware-lab" / "ledger.sqlite3").is_file() and run_one(
                    store, name, origin, backend):
                return name
        except Exception as error:  # noqa: BLE001 - isolate projects without exposing diagnostics
            logger.warning("%s: %s", name, type(error).__name__)
    return None


def _reap_project(name: str, root: Path, backend) -> set[str]:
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
                if not backend.reap(run_id):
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
    return present


def reconcile(store: Store, backend) -> None:
    """Reap every project's stale runs; then, when every project was inspected, the back end's orphans."""
    # Listed before the markers are read: a run that starts meanwhile is then never taken for an orphan.
    containers = backend.containers()
    present, inspected_all = set(), True
    for name in _project_names(store):
        try:
            root = store.evidence_dir(name).parent / "firmware-lab"
            if (root / "ledger.sqlite3").is_file():
                present |= _reap_project(name, root, backend)
        except Exception as error:  # noqa: BLE001 - isolate projects
            inspected_all = False
            logger.warning("%s: %s", name, type(error).__name__)
    if inspected_all:
        backend.reap_orphans(containers, frozenset(present))


class _Readiness:
    """Holds the sign of life while the back end is ready, and through the emulator's restart after each run.

    The grace counts from the first failed check after a success, so a long run does not use it up.
    """

    grace_seconds = 30

    def __init__(self, lease: presence.Lease, backend):
        self.lease, self.backend = lease, backend
        self.failing_since = None

    def check(self) -> bool:
        try:
            ready = self.backend.ready() is True
        except Exception:  # noqa: BLE001 - a dead back end is not a worker error
            ready = False
        now = time.monotonic()
        if ready:
            self.lease.hold()
            self.failing_since = None
        else:
            if self.failing_since is None:
                self.failing_since = now
            if now - self.failing_since >= self.grace_seconds:
                self.lease.release()
        return ready


class Serving:
    """One pass of the worker: reconcile when due, check readiness, then serve at most one run."""

    def __init__(self, store: Store, origin: str, backend, lease: presence.Lease):
        self.store, self.origin, self.backend = store, origin, backend
        self.readiness = _Readiness(lease, backend)
        self.turn = None
        self.next_reconcile = 0.0

    def step(self) -> bool:
        if time.monotonic() >= self.next_reconcile:
            reconcile(self.store, self.backend)
            self.next_reconcile = time.monotonic() + RECONCILE_SECONDS
        if not self.readiness.check():
            return False
        served = poll(self.store, self.origin, self.backend, self.turn)
        if served is None:
            return False
        self.turn = served
        return True


def _terminate(_signum, _frame):
    raise SystemExit(0)


def _backend(args, store: Store):
    if args.backend == "service":
        return execution.ServiceBackend.from_environment(store.root)
    return execution.DockerBackend(args.image, store_label(store.root))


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
    backend = _backend(args, store)
    lease = presence.Lease(store.root, args.origin)
    signal.signal(signal.SIGTERM, _terminate)
    lease.remove_stale()
    serving = Serving(store, args.origin, backend, lease)
    try:
        while True:
            if not serving.step():
                time.sleep(1)
    finally:
        lease.release()


if __name__ == "__main__":
    main()
