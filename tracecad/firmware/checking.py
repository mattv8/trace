"""Answers the checks of a long record in a process of its own, with memory of its own."""

from collections.abc import Callable
from pathlib import Path

from tracecad.firmware.models import Scenario
from tracecad.firmware.recorder import Recorder


def check(root: Path, run_id: str, scenario: Scenario, recorder: Recorder, tick: Callable[[], object]) -> dict:
    """`{"status", "checks"}` as models.evaluate gives it. `tick` is called while it works and may raise to end it."""
    raise NotImplementedError
