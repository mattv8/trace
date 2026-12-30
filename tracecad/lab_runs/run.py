"""One Lab run of this process: what was asked, how far it is, and what it may use."""

import json
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from ..identity.accounting import Usage
from .turns import Turn

if TYPE_CHECKING:
    from ..sim.allowance import Reached

OPEN_STATES = frozenset({"waiting", "running"})


class Member(Protocol):
    """The scheduler needs only an id. A worker never receives the principal's credentials."""

    @property
    def user_id(self) -> str: ...


@dataclass(frozen=True)
class Order:
    """What somebody wants to run. `work` calculates the report; a built-in circuit gets no allowance."""

    name: str
    revision: str
    settings: dict
    design: dict
    work: Callable[..., dict]
    profile: str = "general"
    source: str = "agent"
    kind: str = "lab"  # lab, simulation or submission
    max_seconds: float | None = None
    id: str | None = None
    is_digital: bool = False
    is_private: bool = False
    on_result: Callable[[dict, str | None], None] | None = None
    hosted: dict | None = None
    bulk: bool = False

    @property
    def is_built_in(self) -> bool:
        return self.profile != "general"


class Clock:
    """Counts only while the run works."""

    def __init__(self):
        self._before = 0.0
        self._since: float | None = None

    def start(self) -> None:
        self._since = time.monotonic()

    def pause(self) -> None:
        self._before, self._since = self.seconds(), None

    def seconds(self) -> float:
        return self._before + (time.monotonic() - self._since if self._since is not None else 0.0)


@dataclass(eq=False)
class Run:
    order: Order
    member: Member | None
    max_seconds: float | None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    usage: Usage | None = None
    turn: Turn | None = None
    state: str = "waiting"
    created: float = field(default_factory=time.time)
    started: float | None = None
    ended: float | None = None
    clock: Clock = field(default_factory=Clock)
    reached: "Reached | None" = None
    result: str | None = None
    is_stored: bool = False
    submitted: str | None = None
    reason: dict | None = None
    report: dict | None = None
    report_until: float | None = None
    stop_by: str | None = None
    has_row: bool = False
    is_double: bool = False  # Another process has the row of this id.
    written: dict = field(default_factory=dict)
    error: ValueError | None = None  # What was wrong with the settings.
    row_lock: threading.RLock = field(default_factory=threading.RLock)  # One writer of the row at a time.
    finished: Future = field(default_factory=Future)

    @property
    def key(self) -> tuple[str, str]:
        """Two projects may use the same id."""
        return self.order.name, self.id

    @property
    def is_open(self) -> bool:
        return self.state in OPEN_STATES

    @property
    def offers_a_file(self) -> bool:
        """Whether its report lies in its folder. That of a private design stays in memory."""
        return self.report_until is not None and self.has_row and not self.order.is_private

    @property
    def request(self) -> str:
        """Two requests with the same id are the same one only if this is equal."""
        return json.dumps([self.member.user_id if self.member else None, self.order.revision, self.order.settings, self.order.max_seconds],
                          sort_keys=True)


class RunAllowance:
    """What one run may use. See tracecad.sim.allowance.Allowance."""

    def __init__(self, tick: "Callable[[Run, Reached | None, bool], bool]", run: Run, directory: Path, memory_bytes: int):
        self._tick, self._run = tick, run
        self.directory = directory
        self.memory_bytes = memory_bytes

    def tick(self, reached, can_pause: bool) -> bool:
        return self._tick(self._run, reached, can_pause)
