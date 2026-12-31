"""Whose turn it is: which run gets a free place, and which one gives way. No threads, files or clocks; the time is handed in.

A customer is a member and the way in, so an agent with twenty runs does not hold up its own person. The rule was tried in a
simulation with one, two and more customers, long and short runs and floods of short ones; tests/test_lab_turns.py repeats it.
"""

from collections import Counter
from collections.abc import Hashable
from dataclasses import dataclass

from .limits import LONG_SECONDS

MAX_PAUSED = 4  # Runs of one customer. Each keeps a solver, a helper and a thread.
MAX_BEGUN = 12  # Runs of the process, or twice the places if that is more.
SPARE_BEGUN = 4  # For customers who have none, so that nobody is shut out.
SAME = 1e-6  # Seconds.


@dataclass(eq=False)
class Turn:
    """One run in the queue."""

    customer: Hashable
    waits_since: float
    can_pause: bool = True
    begun: bool = False
    works: bool = False
    is_blocked: bool = False  # It is a large run, and another one has begun.
    place_since: float = 0.0
    worked_in_turn: float = 0.0  # Since its start or its last long pause, before it got its present place.
    paused_at: float = 0.0


class Turns:
    def __init__(self, places: int):
        self.places = places
        self._waiting: list[Turn] = []
        self._working: list[Turn] = []
        self._storing: list[Turn] = []  # Without a place, but not ended.
        self._large: Turn | None = None
        self._ordered: list[Turn] | None = None  # Until something changes. Every waiting run asks for its place in it.

    def enter(self, customer: Hashable, now: float) -> Turn:
        self._ordered = None
        turn = Turn(customer, waits_since=now)
        self._waiting.append(turn)
        return turn

    def leave(self, turn: Turn) -> None:
        self._ordered = None
        if turn in self._working:
            self._working.remove(turn)
        elif turn in self._waiting:
            self._waiting.remove(turn)
        elif turn in self._storing:
            self._storing.remove(turn)
        if self._large is turn:
            self._large = None
            for other in self._waiting:
                other.is_blocked = False

    def give_back(self, turn: Turn) -> None:
        """A run has done its work and needs no place any more. Until it leaves it counts as begun: it still keeps its
        report, its files and a thread."""
        self.leave(turn)
        self._storing.append(turn)

    def set_places(self, places: int, now: float) -> list[Turn]:
        """Change the number of places, also to none, and return the runs that lost theirs: those that had it longest."""
        self.places = places
        able = sorted((turn for turn in self._working if turn.can_pause), key=lambda turn: turn.place_since)
        surplus = able[:max(0, len(self._working) - places)]
        for turn in surplus:
            self._pause(turn, now)
        return surplus

    def fill(self, now: float) -> list[Turn]:
        """Give away every free place and return the runs that got one."""
        started = []
        while len(self._working) < self.places and (chosen := self._next(self._waiting)):
            self._start(chosen, now)
            started.append(chosen)
        return started

    def gives_way(self, turn: Turn, now: float) -> Turn | None:
        """Pause this working run if it is the one to give way now, and return the run that takes its place."""
        if len(self._working) < self.places:
            return None
        chosen = self._next([other for other in self._waiting if other.waits_since <= now])
        if chosen is None or self._giver(chosen, now) is not turn:
            return None
        self._pause(turn, now)
        self._start(chosen, now)
        return chosen

    def takes_large_room(self, turn: Turn, now: float) -> bool:
        """Whether this run may use the memory of a large one. Only one of them has begun; the others lose their place."""
        if self._large in (None, turn):
            self._large = turn
            return True
        self._pause(turn, now)
        turn.is_blocked, turn.waits_since = True, now
        return False

    def insist(self, turn: Turn, now: float) -> None:
        """A paused run turns out to be past the point where it can pause, so it works on without a free place."""
        self._start(turn, now)

    def order(self) -> list[Turn]:
        """The waiting runs in the order in which they would get a place now. Those that may not start yet come last."""
        if self._ordered is None:
            self._ordered = self._in_order()
        return self._ordered

    def _in_order(self) -> list[Turn]:
        places = self._places_held()
        waiting = sorted(self._waiting, key=lambda turn: turn.waits_since)
        ready = [turn for turn in waiting if self._may_start(turn)]
        ordered = []
        while ready:
            chosen = min(ready, key=lambda turn: (places[turn.customer], turn.waits_since))
            ready.remove(chosen)
            places[chosen.customer] += 1
            ordered.append(chosen)
        return ordered + [turn for turn in waiting if turn not in ordered]

    def _places_held(self) -> Counter:
        return Counter(turn.customer for turn in self._working)

    def _may_start(self, turn: Turn) -> bool:
        if turn.begun:
            return not turn.is_blocked
        paused = [other for other in self._waiting if other.begun]
        if sum(other.customer == turn.customer for other in paused) >= MAX_PAUSED:
            return False
        begun = [*paused, *self._working, *self._storing]
        has_begun = any(other.customer == turn.customer for other in begun)
        return len(begun) < max(MAX_BEGUN, 2 * self.places) + (0 if has_begun else SPARE_BEGUN)

    def _next(self, waiting: list[Turn]) -> Turn | None:
        places = self._places_held()
        return min((turn for turn in waiting if self._may_start(turn)),
                   key=lambda turn: (places[turn.customer], turn.waits_since), default=None)

    def _giver(self, chosen: Turn, now: float) -> Turn | None:
        places = self._places_held()

        def has_worked_enough(turn: Turn) -> bool:
            more = places[turn.customer] - places[chosen.customer]
            if more >= 2:
                return True
            if more == 1 or turn.customer == chosen.customer:
                return turn.worked_in_turn + now - turn.place_since >= LONG_SECONDS - SAME
            return now - turn.place_since >= LONG_SECONDS - SAME

        able = [turn for turn in self._working if turn.can_pause and has_worked_enough(turn)]
        return min(able, key=lambda turn: (-places[turn.customer], turn.customer != chosen.customer, turn.place_since), default=None)

    def _start(self, turn: Turn, now: float) -> None:
        self._ordered = None
        self._waiting.remove(turn)
        self._working.append(turn)
        if turn.begun and now - turn.paused_at >= LONG_SECONDS:
            turn.worked_in_turn = 0.0
        turn.begun = turn.works = True
        turn.place_since = now

    def _pause(self, turn: Turn, now: float) -> None:
        self._ordered = None
        self._working.remove(turn)
        self._waiting.append(turn)
        turn.works = False
        turn.worked_in_turn += now - turn.place_since
        turn.paused_at, turn.waits_since = now, now + LONG_SECONDS
