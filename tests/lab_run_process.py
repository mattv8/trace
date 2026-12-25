"""A process of its own with one run, for the tests: `python lab_run_process.py ROOT REVISION KILLED_AT KIND`.

It prints the id of the run once that has a row. With KILLED_AT it kills itself there, as kill -9 would."""

import os
import signal
import sys
import time

from lab_run_fakes import NAME, Solver, ordered, row_of, runs_with, until

from tracecad import field_store, lab_results
from tracecad.lab_runs import ending, rows, running, turns
from tracecad.store import Store


def die(*_):
    os.kill(os.getpid(), signal.SIGKILL)


def die_around(owner, name, *, after=False, when=lambda *_: True):
    step = getattr(owner, name)

    def replaced(*arguments, **options):
        if not when(*arguments):
            return step(*arguments, **options)
        if after:
            step(*arguments, **options)
        return die()

    setattr(owner, name, replaced)


def names_result(*arguments):
    return isinstance(arguments[-1], dict) and arguments[-1].keys() == {"result"}


def ends(*arguments):
    return any(isinstance(value, dict) and value.get("state") == "done" for value in arguments)


STOP_POINTS = {
    "before the id": lambda: die_around(rows, "write", when=names_result),
    "after the id": lambda: die_around(rows, "write", after=True, when=names_result),
    "after the result": lambda: die_around(lab_results, "remember", after=True),
    "after the record": lambda: die_around(field_store, "keep_record", after=True),
    "after the field request": lambda: die_around(field_store, "follow", after=True),
    "after the submission": lambda: die_around(ending, "submit", after=True),
    "before done": lambda: die_around(rows, "write", when=ends),
    "after done": lambda: die_around(rows, "write", after=True, when=ends),
    "after the take-over": lambda: die_around(rows, "take_over", after=True),
}


def main(root, revision, killed_at, kind):
    running.ROW_AFTER_SECONDS = running.WATCH_SECONDS = 0.05
    turns.LONG_SECONDS = 0.2
    store = Store(root)
    store.revision = revision
    if killed_at in STOP_POINTS:
        STOP_POINTS[killed_at]()
    runs, solver = runs_with(store), Solver({**Solver().report, "x": [os.getpid()]})
    if killed_at == "after the take-over":
        runs.listed(NAME)
    if killed_at == "while waiting":
        runs.start(ordered(store, Solver()))
    run = runs.start(ordered(store, solver, kind=kind))
    until(lambda: row_of(store, run))
    if killed_at == "while paused":
        solver.share = 0.42
        time.sleep(0.3)
        runs.start(ordered(store, Solver()))
        until(lambda: run.state == "waiting" and row_of(store, run)["state"] == "waiting")
    print(run.id, flush=True)
    if killed_at.startswith("while"):
        time.sleep(0.1)
        die()
    if killed_at == "never":
        run.finished.result()
        runs.release()
        return
    solver.finish()
    run.finished.result(10)
    time.sleep(5)


if __name__ == "__main__":
    main(*sys.argv[1:])
