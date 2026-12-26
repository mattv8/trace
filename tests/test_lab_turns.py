"""The queue of Lab runs against a model of its rule, from one event to the next, in chosen and in random cases."""

import random
from collections import Counter
from dataclasses import dataclass

import pytest

from tracecad.lab_runs.turns import Turns

MINUTE = 60.0
LONG = 1e9
STEP = 1e-3


@dataclass(eq=False)
class Job:
    who: str
    need: float
    at: float = 0.0
    can_pause: bool = True
    work: float = 0.0
    turn: float = 0.0
    stint: float = 0.0
    waits_since: float = 0.0
    first: float | None = None
    end: float | None = None
    paused_at: float = 0.0
    pauses: int = 0


class Model:
    """The rule, written down a second time as plainly as possible."""

    def __init__(self, jobs, places):
        self.now, self.places = 0.0, places
        self.later = sorted(jobs, key=lambda job: job.at, reverse=True)
        self.waiting, self.working = [], []

    def _candidates(self, *, due):
        places = Counter(job.who for job in self.working)
        paused = Counter(job.who for job in self.waiting if job.first is not None)
        begun = places + paused
        room = max(12, 2 * self.places)

        def may(job):
            return job.first is not None or (begun.total() < room + (0 if begun[job.who] else 4) and paused[job.who] < 4)

        found = [job for job in self.waiting if may(job) and (not due or job.waits_since <= self.now)]
        return min(found, key=lambda job: (places[job.who], job.waits_since), default=None), places

    def _start(self, job):
        self.waiting.remove(job)
        self.working.append(job)
        if job.first is None:
            job.first = self.now
        elif self.now - job.paused_at >= MINUTE:
            job.turn = 0.0
        job.stint = 0.0

    def _pause(self, job):
        self.working.remove(job)
        self.waiting.append(job)
        job.paused_at, job.waits_since = self.now, self.now + MINUTE
        job.pauses += 1

    def settle(self):
        arrived = []
        while self.later and self.later[-1].at <= self.now:
            job = self.later.pop()
            job.waits_since = self.now
            self.waiting.append(job)
            arrived.append(job)
        while len(self.working) < self.places and (chosen := self._candidates(due=False)[0]):
            self._start(chosen)
        while len(self.working) >= self.places:
            chosen, places = self._candidates(due=True)
            if chosen is None:
                break

            def worked(job, chosen=chosen, places=places):
                more = places[job.who] - places[chosen.who]
                return MINUTE if more >= 2 else job.turn if more == 1 or job.who == chosen.who else job.stint

            able = [job for job in self.working if job.can_pause and worked(job) >= MINUTE - 1e-6]
            if not able:
                break
            self._pause(min(able, key=lambda job: (-places[job.who], job.who != chosen.who, -job.stint)))
            self._start(chosen)
        return arrived

    def advance(self, until):
        nexts = [until, *(job.at for job in self.later[-1:]), *(job.waits_since for job in self.waiting if job.waits_since > self.now)]
        for job in self.working:
            nexts += [self.now + job.need - job.work, *(self.now + MINUTE - since for since in (job.turn, job.stint) if since < MINUTE - 1e-6)]
        step = max(min(nexts) - self.now, STEP)
        ended = []
        for job in list(self.working):
            job.work, job.turn, job.stint = job.work + step, job.turn + step, job.stint + step
            if job.work >= job.need - 1e-6:
                job.end = self.now + step
                self.working.remove(job)
                ended.append(job)
        self.now += step
        return ended


def play(jobs, places, until):
    """Drive the queue with the arrivals and ends of the model, and compare who works after every event and between them."""
    model, turns = Model(jobs, places), Turns(places)
    turn_of = {}

    def tick(now):
        moved = True
        while moved:
            moved = [turn for turn in turn_of.values() if turn.works and turns.gives_way(turn, now)]

    def assert_same():
        assert {id(job) for job in model.working} == {id(job) for job, turn in turn_of.items() if turn.works}

    while model.now < until:
        for job in model.settle():
            turn_of[job] = turns.enter(job.who, model.now)
            turn_of[job].can_pause = job.can_pause
        turns.fill(model.now)
        tick(model.now)
        assert_same()
        before = model.now
        ended = model.advance(until)
        if model.now - before > 1:
            tick((before + model.now) / 2)
            assert {id(job) for job in model.working + ended} == {id(job) for job, turn in turn_of.items() if turn.works}
        for job in ended:
            turns.leave(turn_of.pop(job))
    return jobs


def every(who, seconds, need, begin, count):
    return [Job(who, need, begin + index * seconds) for index in range(count)]


def flood(who, lanes=5):
    return [job for lane in range(lanes) for job in every(who, 10, 5, 300 + lane, 60)]


def longs(*names):
    return [Job(who, LONG) for who in names]


CASES = {
    "one long, own short ones": (lambda: longs("A") + every("A", 20, 1, 300, 150), 2, 3600, 0),
    "two long, own short ones": (lambda: longs(*"AA") + every("A", 20, 1, 300, 150), 2, 3600, 40),
    "three long, own short ones": (lambda: longs(*"AAA") + every("A", 20, 1, 300, 150), 2, 3600, 60),
    "agent with 6 long, its person": (lambda: longs(*["agent"] * 6) + every("page", 20, 1, 300, 150), 2, 3600, 0),
    "agent with 20 of 25 minutes, its person": (
        lambda: every("agent", 0, 1500, 0, 20) + every("page", 45, 1, 1800, 60), 2, 6000, 0),
    "own flood": (lambda: longs("A") + flood("A"), 2, 1200, None),
    "flood by another": (lambda: longs("A") + flood("B"), 2, 1200, None),
    "two long, flood by another": (lambda: longs(*"AA") + flood("B"), 2, 1200, None),
    "three customers": (lambda: longs(*"XYZ"), 2, 3600, None),
    "two and one": (lambda: longs(*"XYX"), 2, 3600, None),
    "one that cannot pause": (lambda: [Job("X", LONG, 0, False), Job("Y", LONG), *every("X", 90, 5, 300, 30)], 2, 3600, 60),
    "seven long of three, a short one": (
        lambda: longs(*["agent"] * 3, *["page"] * 3, "member") + every("member", 90, 5, 300, 30), 2, 3600, 130),
    "18 places": (lambda: longs(*["agent"] * 20), 18, 900, None),
    "five customers with 4 long, a sixth": (lambda: longs(*"ABCDE" * 4) + every("F", 60, 1, 600, 40), 2, 3600, 303),
    "X and Y long, a third": (lambda: longs(*"XY") + every("Z", 20, 1, 300, 150), 2, 3600, 60),
    "X and Y long, a third floods": (lambda: longs(*"XY") + flood("Z"), 2, 1200, None),
    "one long, five flood": (lambda: longs("x") + [job for who in "ABCDE" for job in flood(who, 1)], 2, 1200, None),
    "one long, ten flood": (lambda: longs("x") + [job for who in "ABCDEFGHIJ" for job in flood(who, 1)], 2, 1200, None),
    "agent floods with 20 of 50 s": (
        lambda: [Job("agent", 50, turn * 600) for turn in range(6) for _ in range(20)] + every("page", 20, 1, 30, 170), 2, 3600, None),
    "one place, two own long": (lambda: longs(*"AA") + every("A", 20, 1, 300, 150), 1, 3600, 66),
    "one place, agent and person long": (lambda: longs("agent", "page") + every("page", 20, 1, 300, 150), 1, 3600, None),
}


@pytest.mark.parametrize("case", CASES)
def test_the_queue_does_what_its_model_does(case):
    make, places, until, longest_wait = CASES[case]
    jobs = play(make(), places, until)
    waits = [job.first - job.at for job in jobs if job.need < MINUTE and job.at < until - 200 and job.first is not None]
    if longest_wait is not None:
        assert len(waits) == sum(job.need < MINUTE and job.at < until - 200 for job in jobs)
        assert max(waits) <= longest_wait + 1


def test_three_long_runs_of_three_customers_get_the_same_time():
    work = [job.work for job in play(longs(*"XYZ"), 2, 3600)]
    assert max(work) - min(work) <= 2 * MINUTE


@pytest.mark.parametrize("block", range(20))
def test_the_queue_does_what_its_model_does_in_random_cases(block):
    """The model itself is held to its promises: no place stays free while a run may start, no pause is for nothing, and
    every finite run ends if there is time enough."""
    chance = random.Random(block)
    for _ in range(100):
        places = chance.choice((1, 2, 2, 2, 3, 4, 18))
        jobs = [Job(chance.choice("ABCDEF"[:chance.randint(1, 6)]), chance.choice((0.2, 1, 5, 30, 59, 61, 90, 200, 700)),
                    chance.choice((0, chance.uniform(0, 600))), chance.random() > 0.1)
                for _ in range(chance.randint(1, 30))]
        play(jobs, places, sum(job.need for job in jobs) + 700)
        assert all(job.end is not None for job in jobs)
        assert sum(job.work for job in jobs) == pytest.approx(sum(job.need for job in jobs), abs=len(jobs) * STEP * 2)


def test_no_place_stays_free_and_no_pause_is_for_nothing():
    chance = random.Random(7)
    turns, now = Turns(2), 0.0
    inside = []
    for _ in range(5000):
        now += chance.choice((0.0, 0.3, 5, 40, 61))
        if chance.random() < 0.5:
            inside.append(turns.enter(chance.choice("ABC"), now))
        elif inside:
            turns.leave(inside.pop(chance.randrange(len(inside))))
        turns.fill(now)
        for turn in inside:
            if turn.works and (chosen := turns.gives_way(turn, now)):
                assert chosen.works and not turn.works
        works = sum(turn.works for turn in inside)
        assert works <= 2
        if works < 2:
            assert not turns.fill(now)
            assert all(turn.begun is False for turn in inside if not turn.works)


def test_a_run_that_is_being_stored_needs_no_place_and_still_counts_as_begun():
    turns = Turns(1)
    stored = []
    for second in range(12):
        turn = turns.enter("A", second)
        assert turns.fill(second) == [turn]
        turns.give_back(turn)
        stored.append(turn)
    own = turns.enter("A", 12)
    assert turns.fill(12) == [] and turns.order() == [own]
    other = turns.enter("B", 13)
    assert turns.fill(13) == [other], "whoever has none is not shut out"
    turns.leave(other)
    turns.leave(stored[0])
    assert turns.fill(14) == [own]


def test_only_one_large_run_has_begun():
    turns = Turns(3)
    first, second = turns.enter("A", 0), turns.enter("B", 0)
    turns.fill(0)
    assert turns.takes_large_room(first, 1)
    assert turns.order() == []
    assert not turns.takes_large_room(second, 1)
    assert not second.works and turns.order() == [second]
    assert turns.fill(200) == []
    other = turns.enter("C", 201)
    assert turns.fill(201) == [other]
    turns.leave(first)
    assert turns.fill(202) == [second]
    assert turns.takes_large_room(second, 202)


def test_a_paused_run_past_its_solver_works_on_and_the_next_place_stays_empty():
    turns = Turns(1)
    first = turns.enter("A", 0)
    turns.fill(0)
    second = turns.enter("B", 10)
    assert turns.gives_way(first, 59) is None
    assert turns.gives_way(first, 60) is second
    turns.insist(first, 61)
    assert first.works and second.works
    turns.leave(second)
    turns.enter("B", 62)
    assert turns.fill(62) == []


def test_the_order_is_the_one_in_which_places_are_given():
    turns = Turns(2)
    mine = [turns.enter("A", at) for at in (0, 1, 2, 3)]
    other = turns.enter("B", 4)
    order = turns.order()
    assert order == [mine[0], other, mine[1], mine[2], mine[3]]
    turns.fill(5)
    assert mine[0].works and other.works
    assert turns.order() == mine[1:]
    turns.leave(mine[1])
    assert turns.order() == mine[2:]
    newest = turns.enter("B", 6)
    assert turns.order() == [mine[2], newest, mine[3]]
    assert turns.gives_way(mine[0], 60 + 5) is mine[2]
    assert turns.order() == [mine[3], newest, mine[0]]


def test_fewer_places_pause_the_runs_that_had_theirs_longest_and_more_places_let_them_go_on():
    turns = Turns(3)
    first, second, third = (turns.enter(who, at) for at, who in enumerate("abc"))
    for at in range(3):
        turns.set_places(at + 1, at)
        turns.fill(at)
    assert turns.set_places(1, 10.0) == [first, second]
    assert [turn.works for turn in (first, second, third)] == [False, False, True]
    assert turns.fill(11.0) == []
    assert turns.set_places(0, 12.0) == [third]
    assert turns.set_places(3, 13.0) == []
    assert set(turns.fill(13.0)) == {first, second, third}


def test_a_run_that_cannot_pause_keeps_its_place_when_there_are_fewer():
    turns = Turns(2)
    first, second = turns.enter("a", 0.0), turns.enter("b", 0.0)
    turns.fill(0.0)
    first.can_pause = False
    assert turns.set_places(1, 1.0) == [second]
    assert turns.set_places(0, 1.0) == []
    assert first.works
