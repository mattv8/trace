"""Lab runs whose solver is a script of the test: it goes as far as the test says, and ticks like the real one."""

import threading
import time

from tracecad import lab_runs
from tracecad.cli import example
from tracecad.lab_runs import rows
from tracecad.lab_runs.run import Order
from tracecad.lab_runs.running import Runs
from tracecad.sim.allowance import Reached
from tracecad.store import Store

REPORT = {"status": "simulated", "settings": {"bench": "b"}, "x": [0], "traces": [], "checks": []}
NAME = "led-circuit"
PATIENCE_S = 20


def until(condition, seconds=PATIENCE_S, *, what=None):
    deadline = time.monotonic() + seconds
    while not (found := condition()):
        assert time.monotonic() < deadline, f"timed out after {seconds}s waiting for {what or condition!r}"
        time.sleep(0.01)
    return found


def saved_project(root, name=NAME) -> Store:
    store = Store(root)
    store.revision = store.save({**example(NAME), "name": name}, None)["revision"]
    return store


def runs_with(store, places=1) -> Runs:
    """The runs of this process for the store, with so many places."""
    runs = Runs(store, places=places)
    lab_runs._runs[lab_runs._root(store)] = runs
    return runs


class Solver:
    """`share` is how far it is; `finish` lets it end with the report; `evaluate` lets it end its solver first."""

    def __init__(self, report=REPORT):
        self.report = report
        self.share = None
        self.can_pause = True
        self.failure = None
        self.done = threading.Event()
        self.ticks = 0
        self.has_begun = threading.Event()
        self.allowance = None

    def __call__(self, allowance):
        self.allowance = allowance
        self.has_begun.set()
        while not self.done.is_set():
            self.ticks += 1
            reached = None if self.share is None else Reached("s", self.share * 0.01, 0.01, self.share)
            goes_on = allowance.tick(reached, self.can_pause)
            assert goes_on or self.can_pause
            if self.failure:
                raise self.failure
            time.sleep(0.01)
        allowance.tick(Reached("s", 0.01, 0.01, 1.0), False)
        return self.report

    def evaluate(self):
        self.share, self.can_pause = 1.0, False

    def finish(self):
        self.done.set()


def ordered(store, solver, **values) -> Order:
    return Order(**{"name": NAME, "revision": store.revision, "settings": {"bench": "b"}, "work": solver,
                    "design": {"simulation_spec": {"testbenches": []}}, **values})


def row_of(store, run) -> dict | None:
    found = rows.read(store, NAME, "id = ?", (run.id,))
    return found[0] if found else None
