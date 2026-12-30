"""What one simulation may use, and how it ends when that is used up."""

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

TICK_S = 0.15
interrupt_check: ContextVar[Callable[[], None] | None] = ContextVar("simulation_interrupt", default=None)


@contextmanager
def interruptible(check: Callable[[], None]) -> Iterator[None]:
    """Cancel a hosted verification in the coordinator, including its supervised solvers."""
    token = interrupt_check.set(check)
    try:
        yield
    finally:
        interrupt_check.reset(token)


@dataclass(frozen=True)
class Reached:
    """A place on the axis of a run, also before the recording starts."""

    axis: str  # s, V, A, Hz
    value: float
    end: float
    share: float  # Of the simulated time or sweep, 0 to 1.


class Ended(Exception):
    """A run that was ended from outside. It says nothing about the circuit."""

    def __init__(self, code: str, reached: Reached | None = None, *, needed_samples: int | None = None,
                 room_samples: int | None = None, stage: str | None = None, actual_bytes: int | None = None,
                 cap_bytes: int | None = None, killed: bool = False, allocation_failed: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.reached = reached
        # For MEMORY, needed_samples is set only when the run was refused before starting.
        self.needed_samples = needed_samples
        self.room_samples = room_samples
        self.stage = stage
        self.actual_bytes = actual_bytes
        self.cap_bytes = cap_bytes
        self.killed = killed
        self.allocation_failed = allocation_failed


class Broken(Exception):
    """A process of the run is gone and nobody knows why. This is a fault of Trace or of the machine, not of the circuit."""


class Allowance(Protocol):
    """What one run may use. Lab uses a project/host allowance; qualification uses fixed release bounds.

    Studies, gates, and closed loops run without an allowance.
    """

    @property
    def directory(self) -> Path:
        """A folder of its own, on the disk of the data. The owner of the run removes it."""

    @property
    def memory_bytes(self) -> int:
        """For the process that evaluates the run, all copies included."""

    def tick(self, reached: Reached | None, can_pause: bool) -> bool:
        """Whether the run may go on. False pauses it until a later call says True, and comes only if `can_pause` is true.

        Called at least four times a second from start to end, also while the run is paused, evaluated or waits for its
        evaluation. It may raise Ended. No process of the run is left when the caller of `service.run` gets that.
        `reached` is None while it is unknown. Its share is 1 from the moment the solver has ended.
        """


class Course:
    """One run on its way: tells its allowance how far it is. That never goes back."""

    def __init__(self, allowance: Allowance) -> None:
        self.allowance = allowance
        self.reached: Reached | None = None

    def reach(self, place: Reached) -> None:
        if self.reached is None or place.share >= self.reached.share:
            self.reached = place

    def tick(self, can_pause: bool = False) -> bool:
        return self.allowance.tick(self.reached, can_pause)

    def wait_for_turn(self) -> None:
        while not self.tick(can_pause=True):
            time.sleep(TICK_S)

    def ended(self, code: str, **details) -> Ended:
        return Ended(code, self.reached, **details)
