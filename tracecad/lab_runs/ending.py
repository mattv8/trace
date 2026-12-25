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
from pathlib import Path

from .. import lab_results
from . import rows, texts

_LOG = logging.getLogger(__name__)
REPORT = "report.json"
SUBMISSION = "submission"  # The kind of a run whose end also writes the record that simulation_result reads.
TOO_LARGE, NOT_WRITTEN = "", "-"  # Instead of its id, if there is no such record.


def reason(code: str, text: str) -> dict:
    return {"code": code, "text": text}


def hand_over(store, name: str, result: str, design: dict, files: Path) -> None:
    """Give the currents of a stored result to the fields and ask for them. Neither changes what the simulation found."""
    from .. import field_store

    for what, step in (("record", lambda: field_store.keep_record(store, name, result, files)),
                       ("field request", lambda: field_store.follow(store, name, result, design))):
        try:
            step()
        except Exception as error:  # noqa: BLE001 - a field request cannot change simulation outcomes
            _LOG.warning("Lab %s: %s", what, type(error).__name__)


def submit(store, name: str, revision: str, settings: dict, report: dict) -> str:
    """Write the record of simulation_submit and return its id."""
    from ..sim import tools

    try:
        return tools.persist_submission(store, name, revision, settings, report)["id"]
    except ValueError:
        return TOO_LARGE
    except OSError as error:
        _LOG.warning("Lab submission: %s", type(error).__name__)
        return NOT_WRITTEN


def write_report(directory: Path, report: dict) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    unfinished = directory / f"{REPORT}.new"
    unfinished.write_text(json.dumps(report, allow_nan=False))
    unfinished.replace(directory / REPORT)


def read_report(store, name: str, row: dict) -> dict:
    return json.loads((rows.folder(store, name) / row["home"] / row["id"] / REPORT).read_text())


def settle(store, name: str, row: dict, owner: str, close_usage: Callable[[dict, bool], None]) -> None:
    """End an open row that nobody looks after: its owner is gone, or is this process and does not know it. Two may try at
    once; the one that takes the row over does the steps.

    What can fail comes first: before the take-over a failure changes nothing, and the next reader tries again."""
    if row["result"] in lab_results.ids(store, name):
        design = store.inspect(name, row["revision"])["design"]
        values = {"state": "done", "progress": 1.0 if row["progress"] is not None else None, **_submission(store, name, row)}
    else:
        design = None
        values = {"state": "interrupted", "result": None, "reason": json.dumps(_why_gone(row, owner))}
        if row["home"] == owner:
            values["state"] = "failed"
    if not rows.take_over(store, name, row, owner):
        return
    if design is not None:
        hand_over(store, name, row["result"], design, rows.folder(store, name) / row["home"] / row["id"])
    rows.write(store, name, row["id"], owner, {**values, "ended": time.time()})
    if row["usage"]:
        close_usage(row, values["state"] == "done")


def _why_gone(row: dict, owner: str) -> dict:
    if row["home"] == owner:
        return reason("CRASHED", texts.CRASHED)
    return reason("INTERRUPTED", texts.SERVER_GONE if row["on_server"] else texts.PROGRAM_GONE)


def _submission(store, name: str, row: dict) -> dict:
    if row["kind"] != SUBMISSION or row["submitted"] is not None:
        return {}
    report = lab_results.get_result(store, name, row["result"])["report"]
    return {"submitted": submit(store, name, row["revision"], json.loads(row["settings"]), report)}


def settle_all(store, name: str, owner: str, close_usage: Callable[[dict, bool], None]) -> None:
    for row in rows.read(store, name, rows.OPEN):
        if row["owner"] != owner and not rows.is_alive(store, row["owner"]):
            settle(store, name, row, owner, close_usage)


def tidy(store, owner: str, close_usage: Callable[[dict, bool], None]) -> None:
    """At the start of a process: end what dead processes left open, then remove their folders, and their locks last."""
    for name in rows.projects(store):
        try:
            settle_all(store, name, owner, close_usage)
            _remove_folders(store, name)
        except (OSError, ValueError, sqlite3.Error) as error:
            _LOG.warning("Lab runs of %s cannot be settled: %s", name, type(error).__name__)
    rows.remove_abandoned_locks(store)


def _remove_folders(store, name: str) -> None:
    known = rows.read(store, name)
    in_use = {row["home"] for row in known if row["state"] in ("waiting", "running")}
    offered = {row["id"] for row in known if (row["report_until"] or 0) > time.time()}
    for home in [path for path in rows.folder(store, name).iterdir() if path.is_dir()]:
        if home.name in in_use or rows.is_alive(store, home.name):
            continue
        for directory in home.iterdir():
            if directory.name not in offered:
                shutil.rmtree(directory, ignore_errors=True)
        remove_empty(home)


def remove_empty(*directories: Path) -> None:
    for directory in directories:
        try:
            directory.rmdir()
        except OSError:
            return  # Something is in it, or somebody was faster.
