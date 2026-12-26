"""Reads what an emulator writes while it runs, for runs that are no evidence and have no fixed size."""

from collections.abc import Iterator

from tracecad.firmware.models import Scenario

Batch = tuple[list[dict], bytes]


class Recorder:
    """Turns the files of a run into events in the order of time, and frees what it has read."""

    def __init__(self, stage, scenario: Scenario, pins: set[int]):
        self.stage, self.scenario, self.pins = stage, scenario, pins
        self.reached_ns = 0  # Every event before this moment has been handed out.
        self.restarted = False
        self.inconclusive_feedback = False
        self.serial_matches = None

    def poll(self) -> Batch:
        """What is new, at most records.MAX_BATCH_EVENTS events. Nothing new: an empty list and no bytes."""
        raise NotImplementedError

    def finish(self, partial: bool) -> Iterator[Batch]:
        """The last batches, once the emulator has ended. Raises ValueError if the record is not what the scenario asks for.

        `partial` says that the run was ended early."""
        raise NotImplementedError
