"""What follows when a run ends, also when its process is gone. Every step can be repeated.

A run with a result writes the result's id into its row, stores the result, hands its files over, asks for the fields and
is done. Whoever finds an open row without an owner takes it over and does the steps that are missing.
"""

import json
import logging
import shutil
import sqlite3
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from .. import lab_results
from ..identity import accounting
from . import rows, texts

_LOG = logging.getLogger(__name__)
REPORT = "report.json"
SUBMISSION = "submission"  # The kind of a run whose end also writes the record that simulation_result reads.
TOO_LARGE, NOT_WRITTEN = "", "-"  # Instead of its id, if there is no such record.


class NotYet(RuntimeError):
    """A step of settling a run has to be tried again later."""


def reason(code: str, text: str) -> dict:
    return {"code": code, "text": text}


def hand_over(store, name: str, result: str, design: dict, files: Path, tries_again: Callable[[], bool]) -> None:
    """Give the currents of a stored result to the fields and ask for them. Neither changes what the simulation found.

    `tries_again` is asked after a failure that may pass, such as a busy database. It waits, or says that it is enough."""
    from .. import field_store

    for what, step in (("record", lambda: field_store.keep_record(store, name, result, files)),
                       ("field request", lambda: field_store.follow(store, name, result, design))):
        while rows.has_project(store, name):
            try:
                step()
            except Exception as error:  # noqa: BLE001 - a field request cannot change simulation outcomes
                if isinstance(error, sqlite3.OperationalError) and tries_again():
                    continue
                _LOG.warning("Lab result %s: its fields were not handed over (%s): %s", result, what, type(error).__name__)
            break


def submit(store, name: str, revision: str, settings: dict, report: dict, *, lab_result: str | None = None) -> str:
    """Write the record of simulation_submit and return its id. `lab_result` is the stored Lab result, if there is one."""
    from ..sim import tools

    try:
        return tools.persist_submission(store, name, revision, settings, report, lab_result=lab_result)["id"]
    except ValueError:
        return TOO_LARGE
    except OSError as error:
        _LOG.warning("Lab submission: %s", type(error).__name__)
        return NOT_WRITTEN


def write_report(store, name: str, home: str, run: str, report: dict) -> None:
    directory = rows.make_folder(store, name, home, run)
    unfinished = directory / f"{REPORT}.new"
    unfinished.write_text(json.dumps(report, allow_nan=False))
    unfinished.replace(directory / REPORT)


def read_report(store, name: str, row: dict) -> dict:
    return json.loads((rows.folder(store, name) / row["home"] / row["id"] / REPORT).read_text())


def settle(store, name: str, row: dict, owner: str, close_usage: Callable[[dict, bool], None], tries_again: Callable[[], bool],
           *, separate_workers: bool = False) -> None:
    """End an open row that nobody looks after: its owner is gone, or is this process and does not know it. Two may try at
    once; the one that takes the row over does the steps.

    What can fail comes first: before the take-over a failure changes nothing, and the next reader tries again."""
    offline = row["on_server"] == rows.OFFLINE
    if offline and row["started"] is None:
        rows.return_waiting(store, name, row)
        return
    if row["result"] in lab_results.ids(store, name):
        design = store.inspect(name, row["revision"])["design"]
        values = {"state": "done", "progress": 1.0 if row["progress"] is not None else None, **_submission(store, name, row)}
    else:
        design = None
        values = {"state": "interrupted", "result": None, "reason": json.dumps(_why_gone(row, owner))}
        if row["home"] == owner:
            values["state"] = "failed"
    succeeded = has_succeeded(store, name, {**row, **values})
    if not rows.take_over(store, name, row, owner):
        return
    if design is not None:
        hand_over(store, name, row["result"], design, rows.folder(store, name) / row["home"] / row["id"], tries_again)
    values["ended"] = time.time()
    if offline or (separate_workers and row["usage"]):
        # The first split startup can find an unfinished run from a combined server.
        rows.finish(store, name, row["id"], owner, values, succeeded)
    else:
        rows.write(store, name, row["id"], owner, values)
        if row["usage"]:
            close_usage(row, succeeded)
    remove_files(rows.folder(store, name) / row["home"] / row["id"])
    for gone in {row["home"], row["owner"]} - {owner}:
        _remove_home(store, name, gone, _kept(store, name))
        rows.remove_lock(store, gone)


def has_succeeded(store, name: str, row: dict) -> bool:
    """What the books say about an ended run, as at its normal end."""
    if row["state"] != "done":
        return False
    try:
        report = lab_results.get_summary(store, name, row["result"]) if row["result"] else read_report(store, name, row)
    except (OSError, ValueError):
        return True  # Its report has left meanwhile.
    return accounting.has_succeeded(report)


def _why_gone(row: dict, owner: str) -> dict:
    if row["home"] == owner:
        return reason("CRASHED", texts.CRASHED)
    if row["on_server"] == rows.OFFLINE:
        return reason("INTERRUPTED", "The simulation worker restarted while it ran. There is no result.")
    return reason("INTERRUPTED", texts.SERVER_GONE if row["on_server"] else texts.PROGRAM_GONE)


def _submission(store, name: str, row: dict) -> dict:
    if row["kind"] != SUBMISSION or row["submitted"] is not None:
        return {}
    report = lab_results.get_result(store, name, row["result"])["report"]
    return {"submitted": submit(store, name, row["revision"], json.loads(row["settings"]), report, lab_result=row["result"])}


def tidy(store, settle_abandoned: Callable[[str, list[dict]], object]) -> None:
    """At the start of a process: end what dead processes left open, then remove their folders, and their locks last."""
    for name in rows.projects(store):
        try:
            settle_abandoned(name, rows.read(store, name, rows.OPEN))
            kept = _kept(store, name)
            for home in [path.name for path in rows.folder(store, name).iterdir() if path.is_dir()]:
                _remove_home(store, name, home, kept)
        except (OSError, ValueError, sqlite3.Error) as error:
            _LOG.warning("Lab runs of %s cannot be settled: %s", name, type(error).__name__)
    rows.remove_abandoned_locks(store)


def _kept(store, name: str) -> set[str]:
    """The runs whose folders are still needed: open ones, and those whose report is offered."""
    return {row["id"] for row in rows.read(store, name, f"{rows.OPEN} OR report_until > ?", (time.time(),))}


def _remove_home(store, name: str, home: str, kept: set[str]) -> None:
    """Remove what a dead process left in this project."""
    if rows.is_alive(store, home):
        return
    with suppress(FileNotFoundError):  # Somebody else was faster.
        for directory in (rows.folder(store, name) / home).iterdir():
            if directory.name not in kept:
                remove_files(directory)


def remove_files(directory: Path) -> None:
    """Remove the folder of a run, and that of its process if it was the last one."""
    shutil.rmtree(directory, ignore_errors=True)
    remove_empty(directory.parent)


def remove_empty(*directories: Path) -> None:
    for directory in directories:
        try:
            directory.rmdir()
        except OSError:
            return  # Something is in it, or somebody was faster.
