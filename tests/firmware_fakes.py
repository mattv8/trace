"""Test doubles for the firmware back ends: a run folder over a directory, and a back end that runs a function."""

import os
from contextlib import contextmanager
from pathlib import Path

from tracecad.firmware.execution import RunFolder


def folder(path: Path) -> RunFolder:
    """A run folder whose files are the files of `path`; the descriptor stays open for the test."""
    return RunFolder(os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW), Path(path))


class FakeBackend:
    """Stands in for a back end: `execute` calls `function(folder, image, end_ns, pump, run_id, label)`.

    `reap` answers with `reap` (a bool, or a callable returning one) and records each run id it is asked about.
    """

    def __init__(self, function=None, ready=True, reap=True):
        self.function = function
        self._ready = ready
        self._reap = reap
        self.reaped = []
        self.orphan_calls = []
        self.options = []

    def ready(self) -> bool:
        return self._ready

    @contextmanager
    def stage(self, run_id, marker):
        yield marker

    def execute(self, run_id, stage, end_ns, pump, **options):
        self.options.append(options)
        return self.function(stage, "image", end_ns, pump, run_id, "label")

    def reap(self, run_id) -> bool:
        self.reaped.append(run_id)
        return self._reap() if callable(self._reap) else self._reap

    def containers(self) -> dict[str, str]:
        return {}

    def reap_orphans(self, containers, marked) -> None:
        self.orphan_calls.append(frozenset(marked))
