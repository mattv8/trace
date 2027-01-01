"""Which firmware run gets which emulator, and which ones work now. No threads, files or clocks; the time is handed in.

A run waits in the queue until an emulator that serves its kind is free. It then has its place, and works when a
processor is free for it: live views and qualifications always, short runs unless a qualification needs the machine,
long runs by the turns of Lab simulations. While a qualification has its place no long run works, however many processors
there are: its time is fixed, and nobody knows what else the machine does or how its clock falls under load.
"""

from collections import Counter
from collections.abc import Collection, Hashable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from tracecad.lab_runs.turns import Turn, Turns

if TYPE_CHECKING:
    from tracecad.firmware.execution import Place

SHORT_NS = 10_000_000_000
# `web` and `worker` may use two processors each, and a qualification needs one.
CORES_OF_A_QUALIFICATION = 5
CORES_OF_TRACE = 2
PLACES_FOR_ONE_EACH = 6


class Kind(StrEnum):
    """What a run needs of a place. The names are those that a place serves."""

    LIVE = "live"
    LONG = "long"
    SHORT = "short"
    QUALIFICATION = "qualification"


class WaitsFor(StrEnum):
    """Why a run does not work yet, or not now."""

    EMULATOR = "emulator"
    MEMBER = "member"
    LIVE = "live"
    QUALIFICATION = "qualification"
    IMPEDANCE = "impedance"
    TURN = "turn"


class Interlock(Protocol):
    """Keeps a qualification and an impedance calculation apart where the machine is too small for both."""

    def enter(self, kind: str) -> int | None: ...

    def works(self, kind: str) -> bool: ...


def beside_a_qualification(cores: int) -> int:
    """How many live views, short runs and impedance calculations may work while a qualification does. Long runs never do."""
    return max(0, cores - CORES_OF_A_QUALIFICATION)


def takes_turns_with_impedance(places: Sequence["Place"], cores: int) -> bool:
    """Whether a qualification and an impedance calculation never work at the same time (`exclusive` of Interlock)."""
    long_places = sum(Kind.LONG in place.serves for place in places)
    return len(places) < PLACES_FOR_ONE_EACH or cores < long_places + 2 + CORES_OF_A_QUALIFICATION


@dataclass(eq=False)
class Job:
    """One run, from its request until its emulator has ended."""

    member: Hashable
    kind: Kind
    requested: float
    source: str = "page"
    place: "Place | None" = None
    has_begun: bool = False
    at_work: bool = False  # Its emulator may use a processor, or has not yet confirmed that it stands still.
    waits_for: WaitsFor | None = WaitsFor.EMULATOR
    ahead: int = 0  # Waiting runs of its kind of place that go first.
    turn: Turn | None = None
    interlock: int | None = None  # What a qualification holds until it ends. The owner of the job closes it.
    is_told_to_pause: bool = False
    eligible: tuple["Place", ...] | None = None  # Profile-compatible places, in preference order.


class Scheduler:
    def __init__(self, places: Sequence["Place"], cores: int, interlock: Interlock):
        self.places = tuple(places)
        self._cores = cores
        self._beside = beside_a_qualification(cores)
        self._interlock = interlock
        self._takes_turns = takes_turns_with_impedance(self.places, cores)
        self._impedance_works = False
        self._turns = Turns(1)
        self._queue: list[Job] = []
        self._placed: list[Job] = []  # In the order in which they got their place.
        self._long_places = [place for place in self.places if Kind.LONG in place.serves]
        most = len(self._long_places)
        self._most_long = max(1, most - 1)
        self._most_of_member = max(1, most - 1)
        self._most_long_of_member = max(1, most - 2)

    def enter(self, job: Job) -> None:
        self._queue.append(job)

    def leave(self, job: Job) -> None:
        """The run left the queue, or its emulator has ended."""
        if job in self._queue:
            self._queue.remove(job)
            return
        self._placed.remove(job)
        job.at_work = False
        if job.turn is not None:
            self._turns.leave(job.turn)

    def update(self, ready: Collection["Place"], now: float) -> list[Job]:
        """Give away the free places among `ready` and the processors. Return the runs that begin now."""
        self._impedance_works = self._interlock.works("impedance")
        while any(self._gets_place(job, ready, now) for job in self._in_order()):
            pass  # Who is next depends on who holds what.
        self._count_ahead()
        self._divide_processors(now)
        return self._begin()

    def may_work(self, job: Job, now: float, *, can_pause: bool = True) -> bool:
        """Whether the emulator of this run may work now. It is asked again and again, also while it stands still."""
        if job.turn is not None and job.turn.works:
            self._turns.gives_way(job.turn, now)
        if not can_pause or (self._is_meant_to_work(job) and (job.at_work or self._has_room())):
            job.at_work, job.is_told_to_pause, job.waits_for = True, False, None
            return True
        job.is_told_to_pause, job.waits_for = True, WaitsFor.TURN if job.kind is Kind.LONG else WaitsFor.QUALIFICATION
        return False

    def stands_still(self, job: Job) -> None:
        """Its emulator has confirmed that it paused. Until then it counts as at work, however long that takes."""
        if job.is_told_to_pause:
            job.at_work = False

    def _on(self, *kinds: Kind) -> list[Job]:
        return [job for job in self._placed if job.kind in kinds]

    # Places

    def _in_order(self) -> list[Job]:
        """The queue as it is served: the member who holds fewest places, then who has waited longest."""
        held = Counter(job.member for job in self._placed)
        long_last = len(self.places) < 3
        return sorted(self._queue, key=lambda job: (long_last and job.kind is Kind.LONG, held[job.member], job.requested))

    def _gets_place(self, job: Job, ready: Collection["Place"], now: float) -> bool:
        job.waits_for = self._obstacle(job)
        if job.waits_for is not None:
            return False
        place = self._free_place(job, ready)
        if place is None:
            job.waits_for = WaitsFor.EMULATOR
            return False
        if job.kind is Kind.QUALIFICATION:
            job.interlock = self._interlock.enter("qualification")
            if job.interlock is None:
                job.waits_for = WaitsFor.IMPEDANCE if self._interlock.works("impedance") else WaitsFor.EMULATOR
                return False
        elif job.kind is Kind.LONG:
            job.turn = self._turns.enter((job.member, job.source), now)
        job.place = place
        self._queue.remove(job)
        self._placed.append(job)
        return True

    def _obstacle(self, job: Job) -> WaitsFor | None:
        is_qualification = job.kind is Kind.QUALIFICATION
        if self._impedance_works and (len(self.places) == 1 or is_qualification and self._takes_turns):
            return WaitsFor.IMPEDANCE
        if is_qualification:
            return WaitsFor.LIVE if self._fixed_load() > self._beside else None
        if len(self.places) > 1 and job.kind in (Kind.LIVE, Kind.LONG):
            return self._ceiling(job)
        return None

    def _ceiling(self, job: Job) -> WaitsFor | None:
        own = self._own_on_long_places(job)
        if len(own) >= self._most_of_member:
            return WaitsFor.MEMBER
        if job.kind is Kind.LIVE:
            return None
        if sum(other.kind is Kind.LONG for other in own) >= self._most_long_of_member:
            return WaitsFor.MEMBER
        return WaitsFor.EMULATOR if len(self._on(Kind.LONG)) >= self._most_long else None

    def _own_on_long_places(self, job: Job) -> list[Job]:
        return [other for other in self._placed if other.member == job.member and other.place in self._long_places]

    def _fixed_load(self) -> int:
        """Emulators that work without a pause, besides a qualification."""
        return len(self._on(Kind.LIVE)) + self._impedance_works

    def _free_place(self, job: Job, ready: Collection["Place"]) -> "Place | None":
        taken = {other.place for other in self._placed}
        candidates = self.places if job.eligible is None else job.eligible
        free = [place for place in candidates if job.kind in place.serves and place in ready and place not in taken]
        if not free:
            return None
        if job.kind is Kind.SHORT and len(self.places) > 2:
            own = [place for place in free if place not in self._long_places]
            if own:
                return own[0]
            return next((place for place in free if self._may_borrow(job, place)), None)
        return next(iter(free), None)

    def _may_borrow(self, job: Job, place: "Place") -> bool:
        """Keep room for the member's live view if a dedicated short place serves this profile.

        In small mixed pools this may be the profile's only place. Its usual member ceiling still applies,
        and any live or long run waiting for this place goes first.
        """
        dedicated = job.eligible is None or any(
            Kind.SHORT in candidate.serves and candidate not in self._long_places for candidate in job.eligible)
        limit = self._most_of_member - int(dedicated)
        return (len(self._own_on_long_places(job)) < limit
                and not any(other.kind in (Kind.LIVE, Kind.LONG)
                            and (other.eligible is None or place in other.eligible) for other in self._queue))

    def _count_ahead(self) -> None:
        before = {kind: Counter() for kind in Kind}
        for job in self._in_order():
            row = Kind.LONG if job.kind is Kind.LIVE or len(self.places) == 1 else job.kind
            candidates = self.places if job.eligible is None else job.eligible
            places = frozenset(place for place in candidates if job.kind in place.serves)
            job.ahead = sum(count for others, count in before[row].items() if not places.isdisjoint(others))
            before[row][places] += 1

    # Processors

    def _divide_processors(self, now: float) -> None:
        if self._on(Kind.QUALIFICATION):
            for_long_runs = 0
        else:
            shorts = len(self._on(Kind.SHORT))
            for_long_runs = max(1, self._cores - CORES_OF_TRACE - self._fixed_load() - shorts)
        self._turns.set_places(for_long_runs, now)
        self._turns.fill(now)

    def _processors_beside(self) -> int:
        return max(0, self._beside - self._fixed_load())

    def _is_meant_to_work(self, job: Job) -> bool:
        if job.kind is Kind.LONG:
            return job.turn.works
        if job.kind is Kind.SHORT and self._on(Kind.QUALIFICATION):
            return job in self._on(Kind.SHORT)[:self._processors_beside()]
        return True

    def _has_room(self) -> bool:
        """Beside a qualification a live view or a short run begins or goes on only when those that make room for it stand
        still. A long run has no turn then."""
        return not self._on(Kind.QUALIFICATION) or self._others_at_work() < self._beside

    def _qualification_may_begin(self) -> bool:
        return not any(job.at_work for job in self._on(Kind.LONG)) and self._others_at_work() <= self._beside

    def _others_at_work(self) -> int:
        return sum(job.at_work and job.kind is not Kind.QUALIFICATION for job in self._placed) + self._impedance_works

    def _begin(self) -> list[Job]:
        begun = []
        for job in self._placed:
            if job.has_begun:
                continue
            if job.kind is Kind.QUALIFICATION:
                may_begin = self._qualification_may_begin()
                job.waits_for = None if may_begin else WaitsFor.EMULATOR
            else:
                may_begin = self._is_meant_to_work(job) and self._has_room()
                job.waits_for = None if may_begin else WaitsFor.TURN if job.kind is Kind.LONG else WaitsFor.QUALIFICATION
            if may_begin:
                job.has_begun = job.at_work = True
                begun.append(job)
        return begun
