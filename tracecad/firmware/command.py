"""The command line of firmware runs, for `tracecad firmware`."""

import argparse
import base64
import json
import sys
import time

from ..lab_runs import answers
from ..lab_runs.run import OPEN_STATES
from . import owners, presence, runs
from .ledger import MAX_SERIAL_PAGE
from .models import LONGEST_NS
from .service import START_NS, FirmwareUnavailable, Lab

LOOK_SECONDS = 1.0
INTERRUPTED_BY_USER = 130
NO_WORKER = "No firmware worker is running for this store, so the run waits. docs/firmware-lab.md says how to start one."
NO_SERVER_WORKER = "The firmware worker of this server does not answer. Nothing was started. Try again once it is running."


def _chip_time(seconds: float, option: str, least_ns: int) -> int:
    """Seconds of chip time as nanoseconds."""
    is_possible = 0 <= seconds <= LONGEST_NS / runs.NANOSECONDS  # Not so for nan.
    nanoseconds = round(seconds * runs.NANOSECONDS) if is_possible else -1
    if not least_ns <= nanoseconds <= LONGEST_NS:
        raise ValueError(f"{option}: must be between {least_ns / runs.NANOSECONDS:g} and {LONGEST_NS // runs.NANOSECONDS} seconds")
    return nanoseconds


def run(store, options: argparse.Namespace) -> int:
    """0 if the run is open or ended by itself, 1 if it ended early or a qualification did not pass, 130 after Ctrl+C."""
    store.inspect(options.name)
    try:
        return _ACTIONS[options.action](store, options)
    except FirmwareUnavailable:
        raise RuntimeError(NO_SERVER_WORKER) from None
    except KeyError as error:
        if error.args != ("run not found",):
            raise
        raise FileNotFoundError(options.run) from None


def _lab(store) -> Lab:
    """The worker of a server takes hosted runs only, so in its store these are hosted too, whether it answers now or not."""
    return Lab(store, "hosted" if owners.has_server(store.root) else "local", "cli")


def _record(store, options: argparse.Namespace) -> int:
    end_ns = START_NS if options.chip_seconds is None else _chip_time(options.chip_seconds, "--chip-seconds", 1)
    revision = store.inspect(options.name)["revision"]
    return _started(store, options.name, _lab(store).start(options.name, revision, options.ref, end_ns))


def _run(store, options: argparse.Namespace) -> int:
    revision = store.inspect(options.name)["revision"]
    kind = "experiment" if options.experiment else "qualification"
    return _started(store, options.name, _lab(store).run(options.name, revision, options.ref, options.scenario, kind))


def _started(store, name: str, started: dict) -> int:
    run_id = runs.PREFIX + started["id"]
    print(f"Started {run_id}", file=sys.stderr)
    if not presence.available(store.root, started["origin"]):
        print(NO_WORKER, file=sys.stderr)
    return _follow(store, name, run_id)


def _status(store, options: argparse.Namespace) -> int:
    run_id = _with_prefix(options.run)
    return _follow(store, options.name, run_id) if options.wait else _tell(store, options.name, run_id)


def _follow(store, name: str, run_id: str) -> int:
    """Wait for the end and show the way there on one line of a terminal. The run needs nobody who waits."""
    is_shown = sys.stderr.isatty()
    try:
        while (row := answers.found(store, name, run_id))["state"] in OPEN_STATES:
            if is_shown:
                print(f"\r\033[K{runs.progress_text(answers.described(row))}", end="", file=sys.stderr, flush=True)
            time.sleep(LOOK_SECONDS)
    except KeyboardInterrupt:
        print(f"{chr(10) if is_shown else ''}The run goes on. Follow it with: tracecad firmware {name} status {run_id} --wait\n"
              f"End it with: tracecad lab {name} --stop {run_id}", file=sys.stderr)
        return INTERRUPTED_BY_USER
    if is_shown:
        print("\r\033[K", end="", file=sys.stderr, flush=True)
    return _tell(store, name, run_id)


def _tell(store, name: str, run_id: str) -> int:
    row = answers.found(store, name, run_id)
    described = answers.described(row)
    print(json.dumps({"run": described, "checks": row["firmware"]["checks"]}, allow_nan=False))
    if described["reason"] is not None:
        print(described["reason"]["text"], file=sys.stderr)
        return 1
    has_failed = row["firmware"]["kind"] == "qualification" and described["state"] == "done" and row["firmware"]["status"] != "pass"
    return int(has_failed)


def _trace(store, options: argparse.Namespace) -> int:
    lab, run_id = _lab(store), _plain(options.run)
    page = lab.trace(options.name, run_id, from_ns=_chip_time(options.from_seconds, "--from", 0))
    while True:
        for event in page["events"]:
            print(json.dumps(event, allow_nan=False))
        if not page["more"]:
            return 0
        page = lab.trace(options.name, run_id, page["next"])


def _serial(store, options: argparse.Namespace) -> int:
    lab, run_id, after, has_more = _lab(store), _plain(options.run), 0, True
    while has_more:
        page = lab.serial(options.name, run_id, after, MAX_SERIAL_PAGE)
        sys.stdout.buffer.write(base64.b64decode(page["data"]))
        after, has_more = page["next"], page["more"]
    sys.stdout.buffer.flush()
    return 0


def _plain(run_id: str) -> str:
    return runs.plain_id(run_id) or run_id


def _with_prefix(run_id: str) -> str:
    return runs.PREFIX + _plain(run_id)


_ACTIONS = {"record": _record, "run": _run, "status": _status, "trace": _trace, "serial": _serial}
