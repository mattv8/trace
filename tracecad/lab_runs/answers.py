"""What the page, agents and the command line read about Lab runs, and how they wait for one without holding a thread."""

import asyncio
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress

from anyio import CapacityLimiter, to_thread

from .. import lab_results
from ..firmware import runs as firmware_runs
from ..identity.context import current
from ..identity.db import connect
from . import DEFAULT_SECONDS, NOBODY, ending, limit, runs_of, set_limit, texts
from .run import OPEN_STATES, Order, Run

MAX_WAIT_SECONDS = 23.0  # For a change. With the looks into the store around it an answer takes 25 s at most: some clients give up at 30 s.
LOOK_SECONDS, LAST_LOOK_SECONDS = 6.0, 1.0  # A busy database holds one look for 5 s. The last one has a known state to fall back on.
START_SECONDS = 15.0
STOP_WAIT_SECONDS = 3.0
LOOK_AGAIN_SECONDS = 0.25
LOOK_ELSEWHERE_SECONDS = 0.5  # At a run of another process.
_LOOKERS = CapacityLimiter(4)  # Of their own: forty waiting agents must not take the threads that serve everybody.
_LOOKS: set[asyncio.Task] = set()  # The event loop alone would let go of them.
TOO_LARGE_TO_COMPARE = "This summary is larger than the 256 KiB that simulation_result and simulation_compare read."
REMOVED = "Its result is no longer stored: the list of results keeps the newest ones. Start it again to get a new one."
NOT_WRITTEN_TO_COMPARE = "The summary for simulation_result and simulation_compare could not be written."


class Unavailable(RuntimeError):
    def __init__(self, message="The database of this project is busy. Try again in a moment."):
        super().__init__(message)


class WorkerUnavailable(Unavailable):
    def __init__(self):
        super().__init__("The simulation worker is unavailable. Try again in a moment.")


class InvalidSettings(ValueError):
    """A field-specific error safe to return before publishing a run."""


@contextmanager
def in_plain_words() -> Iterator[None]:
    try:
        yield
    except sqlite3.OperationalError:
        raise Unavailable from None


async def look(step: Callable, *arguments, within: float = LOOK_SECONDS, **options):
    """Do something short that touches the store, away from the event loop. Unavailable if it takes longer than this.

    One that is given up keeps its place until its thread has ended, so there are never more threads than places. One that
    has not begun by then never does."""
    is_given_up = threading.Event()

    def unless_given_up():
        return None if is_given_up.is_set() else step(*arguments, **options)

    task = asyncio.create_task(to_thread.run_sync(unless_given_up, limiter=_LOOKERS))
    _LOOKS.add(task)
    task.add_done_callback(_forget)
    try:
        await asyncio.wait({task}, timeout=within)
        if not task.done():
            raise Unavailable
        with in_plain_words():
            return task.result()
    finally:
        is_given_up.set()


def _forget(task: asyncio.Task) -> None:
    _LOOKS.discard(task)
    if not task.cancelled():
        task.exception()  # Read, so that nobody complains about one that nobody waited for.


# Waiting

def deadline(wait_s: float) -> float:
    """Until when a request that has just arrived waits, on the monotonic clock."""
    return time.monotonic() + min(max(0.0, wait_s), MAX_WAIT_SECONDS)


async def start(store, order: Callable[[], Order], until: float) -> tuple[Run | None, str]:
    """Start what `order` describes and wait for its end, at most until this moment of the monotonic clock. Returns the
    run, or None if its id was known, and the id. A run that has not ended with a report has a row then."""
    def accept() -> tuple[Run | None, str]:
        wanted = order()
        run = runs_of(store).start(wanted)
        return run, run.id if run else wanted.id

    run, run_id = await look(accept, within=START_SECONDS)
    if run is None:
        return None, run_id
    if runs_of(store).remote:
        return await _remote_answer(store, run, until), run_id
    await _end_of(run, until)
    if run.state != "done" and run.error is None:
        with suppress(Unavailable):
            await look(runs_of(store).keep_row_if_possible, run, within=LAST_LOOK_SECONDS)
        if run.is_double:
            await look(runs_of(store).is_known, run)
            return None, run_id
    return run, run_id


async def _remote_answer(store, run: Run, until: float) -> Run:
    """Only the offline process owns the run. Fill the caller's answer from its committed state."""
    name = run.order.name
    if time.monotonic() >= until:
        return run
    row = await look(public_row, store, name, run.id)
    row = await _follow(store, row, name, until, lambda item: item["state"] not in OPEN_STATES)
    run.state = row["state"]
    if run.state == "done" and run.order.kind != ending.SUBMISSION:
        run.report = await look(report_of, store, name, row)
        if run.report is None:
            raise Unavailable
    elif run.state == "failed" and row["reason"]:
        reason = json.loads(row["reason"])
        if reason["code"] == "INVALID":
            run.error = ValueError(reason["text"])
    return run


async def _end_of(run: Run, until: float) -> None:
    if not run.finished.done():
        await asyncio.wait({asyncio.wrap_future(run.finished)}, timeout=max(0.0, until - time.monotonic()))


async def _follow(store, row: dict, name: str, until: float, is_over: Callable[[dict], bool]) -> dict:
    """The row of a run once `is_over` accepts it, or as it is at the end of the time. While the database is busy, the
    last known state holds."""
    runs, run_id = runs_of(store), row["id"]
    is_last = False
    while not is_over(row) and not is_last:
        left = max(0.0, until - time.monotonic())
        is_here = runs.owns(name, run_id)
        await asyncio.sleep(min(left, LOOK_AGAIN_SECONDS if is_here else LOOK_ELSEWHERE_SECONDS))
        is_last = time.monotonic() >= until
        if is_here and runs.state_of(name, run_id) == row["state"] and not is_last:
            continue
        with suppress(Unavailable):
            row = await look(found, store, name, run_id, within=LAST_LOOK_SECONDS)
    return row


async def when_changed(store, name: str, run_id: str, until: float) -> dict:
    first = await look(found, store, name, run_id)
    return await _follow(store, first, name, until, lambda row: row["state"] not in OPEN_STATES or row["state"] != first["state"])


async def stop(store, name: str, run_id: str) -> dict:
    """Ask a run to stop and return its row as soon as it has ended, or as it is after a moment."""
    until = time.monotonic() + STOP_WAIT_SECONDS
    row = await look(found, store, name, run_id)
    if row["state"] in OPEN_STATES:
        member = current()
        by = member.user_id if member else NOBODY
        if firmware_runs.plain_id(run_id):
            await look(firmware_runs.ask_to_stop, store, name, run_id, by)
        else:
            await look(runs_of(store).stop, name, run_id, by)
        row = await _follow(store, row, name, until, lambda row: row["state"] not in OPEN_STATES)
    return row


def found(store, name: str, run_id: str) -> dict:
    """The row of a run. That of a firmware run has other columns, but the same `id`, `state`, `private`, `member` and `stop_by`."""
    if firmware_runs.plain_id(run_id):
        return firmware_runs.found(store, name, run_id)
    row = runs_of(store).find(name, run_id)
    if row is None:
        raise FileNotFoundError(run_id)
    return row


# Answers

def _names(rows: list[dict]) -> dict[str, str]:
    """The names of the other members in these rows."""
    member = current()
    others = {row[key] for row in rows for key in ("member", "stop_by")} - {None, NOBODY, member and member.user_id}
    if member is None or not others:
        return {}
    with connect(member.db) as conn:
        return {user["id"]: user["display_name"]
                for user in conn.execute("SELECT id, display_name FROM users WHERE id = ANY(%s)", (list(others),))}


def _described(row: dict, names: dict[str, str]) -> dict:
    member = current()
    people = {"mine": member is None or row["member"] == member.user_id, "by": names.get(row["member"]), "stopped_by": names.get(row["stop_by"])}
    if "firmware" in row:
        return firmware_runs.described(row, **people)
    return {**{key: row[key] for key in ("id", "revision")}, "settings": json.loads(row["settings"]),
            **{key: row[key] for key in ("profile", "source")},
            **people, "state": row["state"], "ahead": row["ahead"], **{key: texts.iso_text(row[key]) for key in ("created", "started", "ended")},
            "seconds": row["seconds"], "max_seconds": row["max_seconds"], "own_limit": bool(row["own_limit"]), "progress": row["progress"],
            "reached": row["reached"] and json.loads(row["reached"]), "needs_seconds": row["needs_seconds"], "result": row["result"],
            "report_until": texts.iso_text(row["report_until"]), "reason": row["reason"] and json.loads(row["reason"])}


def described(row: dict) -> dict:
    """One run with its complete settings."""
    return _described(row, _names([row]))


def listing(store, name: str, *, with_private: bool) -> dict:
    rows = [row for row in runs_of(store).listed(name) if with_private or not row["private"]]
    firmware = firmware_runs.listed(store, name)
    names = _names(rows + firmware)
    listed = [_described(row, names) for row in rows]
    return {"runs": [{**run, "settings": lab_results.listed_settings(run["settings"])} for run in listed],
            "firmware": [_described(row, names) for row in firmware], "places": firmware_runs.places(store),
            "max_seconds": limit(store, name), "default_seconds": DEFAULT_SECONDS}


def public_row(store, name: str, run_id: str) -> dict:
    """A run that HTTP and hosted tools may show. A private model is not even mentioned."""
    row = found(store, name, run_id)
    if row["private"]:
        raise FileNotFoundError(run_id)
    return row


def report_of(store, name: str, row: dict) -> dict | None:
    """The complete report of a run that is done, stored or not."""
    if row["result"] is not None:
        return lab_results.get_result(store, name, row["result"])["report"]
    return runs_of(store).report(name, row)


# For agents

def for_agents(run: dict) -> dict:
    """The run, and after a time limit what gives it a sensible one. The fixed minute of older versions was none of these."""
    if not run["reason"] or run["reason"]["code"] != "LIMIT" or run["max_seconds"] is None:
        return run
    again = texts.next_limit(run["needs_seconds"], run["max_seconds"])
    advice = (f"Raise the limit with lab_limit(max_seconds={again:.0f}), then start it again." if "firmware" in run
              else f"Start it again with max_seconds={again:.0f}.")
    return {**run, "reason": {**run["reason"], "text": f"{run['reason']['text']} {advice}"}}


def answer(store, name: str, row: dict, *, hosted: bool, with_report: bool = False) -> dict | None:
    """What the tool that started a run returns once it is done. None if there is nothing. A firmware run keeps a record
    however it ended."""
    if "firmware" in row:
        return firmware_runs.answer(row)
    if row["state"] != "done":
        return None
    try:
        return _finished(store, name, row, hosted=hosted, with_report=with_report)
    except FileNotFoundError:
        if row["result"] is None or row["result"] in lab_results.ids(store, name):
            raise
        return {"id": None, "revision": row["revision"], "note": REMOVED}


def _finished(store, name: str, row: dict, *, hosted: bool, with_report: bool) -> dict | None:
    if row["profile"] == "legacy-passive":
        return report_of(store, name, row)
    if row["kind"] == ending.SUBMISSION:
        from ..sim import tools

        if row["submitted"] not in (None, ending.TOO_LARGE, ending.NOT_WRITTEN):
            return tools.read_result(store, name, row["submitted"], row["revision"], hosted=hosted)
        note = TOO_LARGE_TO_COMPARE if row["submitted"] == ending.TOO_LARGE else NOT_WRITTEN_TO_COMPARE
        lab_note = "The Lab result is stored." if row["result"] else "lab_run_status with report=true has the whole report."
        if with_report and row["result"] is None:
            return report_of(store, name, row)
        return {"id": None, "lab_result": row["result"], "revision": row["revision"], "note": f"{note} {lab_note}"}
    if with_report:
        return report_of(store, name, row)
    if row["result"] is not None:
        summary = lab_results.get_summary(store, name, row["result"])
    else:
        report = report_of(store, name, row)
        summary = report and {"id": None, "revision": row["revision"], **lab_results.summary_of(report)}
    return summary and {**summary, "settings": lab_results.listed_settings(summary["settings"])}


def change_limit(store, name: str, max_seconds: object, run_id: str | None = None, *, raise_only: bool = False) -> dict:
    with in_plain_words():
        return {"max_seconds": set_limit(store, name, max_seconds, run_id, raise_only=raise_only)}
