"""Test doubles for the firmware back ends: a run folder over a directory, and a back end that runs a function."""

import inspect
import json
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

import pytest

from tracecad.firmware import runner
from tracecad.firmware.execution import RunFolder, open_directory
from tracecad.sim.allowance import Reached

_folders = None


@pytest.fixture(autouse=True)
def cleanup_folders():
    global _folders
    with ExitStack() as stack:
        _folders = stack
        try:
            yield
        finally:
            _folders = None


def folder(path: Path) -> RunFolder:
    """A run folder whose files are the files of `path`; the descriptor stays open for the test."""
    if _folders is None:
        raise RuntimeError("folder requires the cleanup_folders fixture")
    return RunFolder(_folders.enter_context(open_directory(path)), Path(path))


class Alone:
    """The turnstile of a run that has the machine for itself, unless a test says otherwise."""

    def __init__(self):
        self.waits_for = None
        self.is_closing = False
        self.given_back = 0
        self.has_stood_still = False

    def may_work(self, can_pause: bool) -> bool:
        return self.waits_for is None or not can_pause

    def stands_still(self) -> None:
        self.has_stood_still = True

    def give_back(self) -> None:
        self.given_back += 1


def run_one(store, name, origin, backend, turnstile=None) -> bool:
    return runner.run_one(store, name, origin, backend, turnstile or Alone())


class FakeBackend:
    """Stands in for a back end: `execute` calls `function(folder, image, end_ns, pump, run_id, label)`.

    A function with a parameter `allowance` gets that of the run, or None. `reap` answers with `reap` (a bool, or a
    callable returning one) and records each run id it is asked about.
    """

    def __init__(self, function=None, ready=True, reap=True):
        self.function = function
        self._ready = ready
        self._reap = reap
        self.reaped = []
        self.orphan_calls = []
        self.options = []
        self.is_first = True

    def hold(self) -> bool:
        return self.is_first

    def ready(self) -> bool:
        return self._ready

    @contextmanager
    def stage(self, run_id, marker):
        yield marker

    def execute(self, run_id, stage, end_ns, pump, **options):
        self.options.append(options)
        wants_allowance = "allowance" in inspect.signature(self.function).parameters
        extra = {"allowance": options.get("allowance")} if wants_allowance else {}
        return self.function(stage, "image", end_ns, pump, run_id, "label", **extra)

    def reap(self, run_id) -> bool:
        self.reaped.append(run_id)
        return self._reap() if callable(self._reap) else self._reap

    def containers(self) -> dict[str, str]:
        return {}

    def reap_orphans(self, containers, marked) -> None:
        self.orphan_calls.append(frozenset(marked))


class FakeRecorder:
    """Reads what a FakeEmulator writes: one event per line, and the chip time."""

    restarted = inconclusive_feedback = False
    serial_matches = None

    def __init__(self, stage, scenario, pins, *, evidence=False, live=False):
        self._path = stage.path / "events"
        self._offset = 0
        self.reached_ns = 0
        self._end_ns = scenario.end_ns

    def poll(self):
        if not self._path.exists():
            return [], b""
        with self._path.open("rb") as source:
            source.seek(self._offset)
            data = source.read()
        self._offset += len(data)
        events = [json.loads(line) for line in data.splitlines()]
        if events:
            self.reached_ns = events[-1]["at_ns"] + 1
        return events, b"." * len(events)

    def finish(self, partial):
        yield self.poll()
        if not partial:
            self.reached_ns = self._end_ns


class FakeEmulator(FakeBackend):
    """An emulator that works in real time: a chip second takes `pace` seconds, and it needs `restart` seconds after a run.

    `at_work` are the emulators that work now, shared by all emulators of one machine."""

    def __init__(self, at_work: set, *, pace=0.1, restart=0.05):
        super().__init__()
        self._at_work, self._pace, self._restart = at_work, pace, restart
        self._ready_at = 0.0
        self.runs = []
        self.is_dead = threading.Event()
        self.confirms_pauses, self.may_end = threading.Event(), threading.Event()
        self.confirms_pauses.set()
        self.may_end.set()

    def ready(self) -> bool:
        return not self.is_dead.is_set() and time.monotonic() >= self._ready_at

    def execute(self, run_id, stage, end_ns, pump, *, realtime=False, allowance=None):
        self.options.append({"allowance": allowance is not None, "realtime": realtime})
        self.runs.append(run_id)
        kind = "live" if realtime else "user" if allowance else "qualification"
        try:
            with (stage.path / "events").open("a") as output:
                return self._emulate((run_id, kind), end_ns, pump, output, allowance, can_pause=not realtime)
        finally:
            self._at_work.discard((run_id, kind))
            self._ready_at = time.monotonic() + self._restart

    def _emulate(self, name, end_ns, pump, output, allowance, *, can_pause):
        from tracecad.firmware.execution import STOP

        chip_ns, last = 0, time.monotonic()
        if allowance:
            allowance.accepted()
        while chip_ns < end_ns:
            works = allowance is None or allowance.tick(Reached("s", chip_ns / 1e9, end_ns / 1e9, chip_ns / end_ns), can_pause)
            now = time.monotonic()
            if works:
                self._at_work.add(name)
                chip_ns = min(end_ns if self.may_end.is_set() else end_ns - 1, chip_ns + int((now - last) / self._pace * 1e9))
                output.write(json.dumps({"at_ns": max(0, chip_ns - 1), "kind": "gpio", "gpio": 32, "level": 1}) + "\n")
                output.flush()
            else:
                self._at_work.discard(name)
                if self.confirms_pauses.is_set():
                    allowance.stands_still()
            last = now
            if self.is_dead.is_set():
                raise ValueError("emulator disconnected")
            if pump() is STOP:
                return "engine"
            time.sleep(0.01)
        if allowance:
            allowance.emulator_ended()
        return "engine"
