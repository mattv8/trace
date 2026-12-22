"""Polling worker for existing project firmware queues."""

import argparse
import fcntl
import logging
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

from tracecad.firmware import execution
from tracecad.firmware.ledger import Ledger
from tracecad.firmware.runner import run_one, staging_guard, store_label
from tracecad.logs import configure_logging
from tracecad.store import SLUG, Store

logger = logging.getLogger("tracecad.firmware.worker")


def _project_names(store: Store):
    projects = store.root / "projects"
    if projects.is_dir():
        for path in sorted(projects.iterdir(), key=lambda item: item.name):
            if path.is_dir() and SLUG.fullmatch(path.name) and (path / "head.json").is_file():
                yield path.name


def poll(store: Store, origin: str, image: str) -> bool:
    worked = False
    for name in _project_names(store):
        try:
            if (store.evidence_dir(name).parent / "firmware-lab" / "ledger.sqlite3").is_file():
                worked = run_one(store, name, origin, image) or worked
        except Exception as error:  # noqa: BLE001 - isolate projects without exposing diagnostics
            logger.warning("%s: %s", name, type(error).__name__)
    return worked


def _remove_container(name: str) -> bool:
    try:
        result = subprocess.run(
            ["docker", "rm", "-f", name], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
            timeout=execution._DOCKER_SECONDS, env=execution._environment(), check=False,
        )
        return result.returncode == 0 or "No such container" in result.stderr
    except (OSError, subprocess.SubprocessError):
        return False


def reconcile(store: Store) -> None:
    label = store_label(store.root)
    available = False
    containers = {}
    try:
        result = subprocess.run(
            ["docker", "ps", "-a", "--filter", "label=trace.firmware.store=" + label,
             "--format", '{{.Names}}\t{{.Label "trace.firmware.run"}}'],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=execution._DOCKER_SECONDS, env=execution._environment(), check=False,
        )
        if result.returncode == 0:
            available = True
            for line in result.stdout.splitlines():
                parts = line.split("\t")
                if len(parts) == 2 and re.fullmatch(r"[0-9a-f]{32}", parts[1]):
                    containers[parts[0]] = parts[1]
    except (OSError, subprocess.SubprocessError):
        pass
    protected = set()
    inspected_all = True
    for name in _project_names(store):
        try:
            root = store.evidence_dir(name).parent / "firmware-lab"
            if not (root / "ledger.sqlite3").is_file():
                continue
            ledger = Ledger(root)
            with staging_guard(root):
                live = set()
                for path in root.iterdir():
                    match = re.fullmatch(r"trace-firmware-([0-9a-f]{32})", path.name)
                    if not match or path.is_symlink() or not path.is_dir():
                        continue
                    run_id = match.group(1)
                    try:
                        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                        try:
                            try:
                                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            except BlockingIOError:
                                protected.add(run_id)
                                live.add(run_id)
                                continue
                            if not available:
                                continue
                            if path.name in containers and not _remove_container(path.name):
                                protected.add(run_id)
                                continue
                            ledger.abandon(run_id)
                            shutil.rmtree(path)
                            containers.pop(path.name, None)
                        finally:
                            os.close(descriptor)
                    except Exception as error:  # noqa: BLE001 - isolate each staging item
                        protected.add(run_id)
                        live.add(run_id)
                        logger.warning("%s: %s", name, type(error).__name__)
                ledger.expire(live)
        except Exception as error:  # noqa: BLE001 - isolate projects
            inspected_all = False
            logger.warning("%s: %s", name, type(error).__name__)
    if not available or not inspected_all:
        return
    for container, run_id in containers.items():
        if run_id not in protected:
            _remove_container(container)


def _terminate(_signum, _frame):
    raise SystemExit(0)


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser()
    parser.add_argument("--origin", required=True, choices=("local", "hosted"))
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    store = Store(Path(os.environ.get("TRACE_HOME", ".trace")).resolve())
    signal.signal(signal.SIGTERM, _terminate)
    next_reconcile = 0.0
    while True:
        now = time.monotonic()
        if now >= next_reconcile:
            reconcile(store)
            next_reconcile = time.monotonic() + 60
        if not poll(store, args.origin, args.image):
            time.sleep(1)


if __name__ == "__main__":
    main()
