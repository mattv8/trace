"""Which firmware run gets which emulator, played through with a fake machine: every emulator lives at least 12 s, and an
emulator that is told to stand still goes on for up to a quarter of a second."""

import itertools
import random
from dataclasses import dataclass

import pytest

from tracecad.firmware.execution import places
from tracecad.firmware.scheduler import (
    Job,
    Kind,
    Scheduler,
    WaitsFor,
    beside_a_qualification,
    takes_turns_with_impedance,
)

LIFE = 12.0
FOREVER = 1e9
AT_ONCE = 2.0  # Of a request, or when what it waited for ends.
IMPEDANCE = "impedance"


@dataclass(eq=False)
class Run:
    who: str
    kind: str
    at: float
    need: float = FOREVER
    began: float | None = None
    ended: float | None = None
    work: float = 0.0
    works: bool = False
    pauses: int = 0
    job: Job | None = None

    @property
    def waited(self) -> float | None:
        return None if self.began is None else self.began - self.at


class FakeInterlock:
    """As the real one: never both, and who went last lets the other begin for some seconds."""

    def __init__(self, exclusive: bool):
        self.exclusive, self.now = exclusive, 0.0
        self.working: set[str] = set()
        self.last, self.last_until = None, 0.0

    def enter(self, kind: str) -> int | None:
        if self.exclusive and (self.working or (self.last == kind and self.now < self.last_until)):
            return None
        self.working.add(kind)
        return 1

    def leave(self, kind: str) -> None:
        self.working.discard(kind)
        self.last, self.last_until = kind, self.now + LIFE + 3

    def works(self, kind: str) -> bool:
        return kind in self.working


class Machine:
    def __init__(self, count: int, cores: int, runs: list[Run]):
        self.places = places([f"/run/{index}" for index in range(count)])
        self.cores = cores
        self.interlock = FakeInterlock(takes_turns_with_impedance(self.places, cores))
        self.scheduler = Scheduler(self.places, cores, self.interlock)
        self.free_at = dict.fromkeys(self.places, 0.0)
        self.runs = runs
        self.impedance_place = next(place for place in self.places if IMPEDANCE in place.serves)
        self.now = 0.0
        self.most_beside = 0

    def play(self, until: float) -> "Machine":
        calm = 0.0
        while self.now < until:
            state = [(run.began, run.ended, run.works) for run in self.runs]
            step = 0.25 if calm < 2 or any(self.now < run.at < self.now + 1 for run in self.runs) else 1.0
            self._step(step)
            self.now += step
            calm = 0.0 if state != [(run.began, run.ended, run.works) for run in self.runs] else calm + step
        return self

    def _step(self, step: float) -> None:
        self.interlock.now = self.now
        for run in self.runs:
            if run.kind != IMPEDANCE and run.job is None and run.at <= self.now:
                run.job = Job(run.who, Kind(run.kind), run.at)
                self.scheduler.enter(run.job)
        self._impedance()
        ready = {place for place, free_at in self.free_at.items() if free_at <= self.now and not self._uses_impedance(place)}
        begun = self.scheduler.update(ready, self.now)
        for run in self._open():
            if run.job in begun:
                run.began, run.works = self.now, True
        physical = [run for run in self.runs if run.works]
        for run in self._open():
            if run.job.has_begun and run.job not in begun:
                works = self.scheduler.may_work(run.job, self.now)
                run.pauses += run.works and not works
                if not works and not run.works:
                    self.scheduler.stands_still(run.job)
                run.works = works
        self._check(physical + [run for run in self.runs if run.works and run not in physical])
        for run in physical:
            run.work += step
            if run.work >= run.need:
                self._end(run, self.now + step)

    def _open(self) -> list[Run]:
        return [run for run in self.runs if run.job is not None and run.ended is None]

    def _uses_impedance(self, place) -> bool:
        return place is self.impedance_place and self.interlock.works(IMPEDANCE)

    def _impedance(self) -> None:
        waiting = next((run for run in self.runs if run.kind == IMPEDANCE and run.at <= self.now and run.began is None), None)
        place = self.impedance_place
        taken = any(run.job.place is place for run in self._open())
        if waiting and not taken and self.free_at[place] <= self.now and not self.interlock.works(IMPEDANCE) and self.interlock.enter(IMPEDANCE):
            waiting.began, waiting.works = self.now, True

    def _end(self, run: Run, now: float) -> None:
        run.ended, run.works = now, False
        if run.kind in (IMPEDANCE, "qualification"):
            self.interlock.leave(run.kind)
        place = self.impedance_place if run.kind == IMPEDANCE else run.job.place
        self.free_at[place] = max(now, run.began + LIFE) + 1
        if run.job is not None:
            self.scheduler.leave(run.job)

    def _check(self, working: list[Run]) -> None:
        kinds = [run.kind for run in working]
        if "qualification" in kinds:
            assert len(kinds) - 1 <= beside_a_qualification(self.cores), kinds
            assert kinds.count("qualification") == 1
            assert "long" not in kinds
            assert not (self.interlock.exclusive and IMPEDANCE in kinds)
            self.most_beside = max(self.most_beside, len(kinds) - 1)
        on_places = [run.job.place for run in self._open() if run.job.place is not None]
        assert len(on_places) == len(set(on_places))


def play(count, cores, *runs, until=400.0) -> list[Run]:
    Machine(count, cores, list(runs)).play(until)
    return list(runs)


def begins_at_once(run: Run) -> bool:
    return run.waited is not None and run.waited <= AT_ONCE


ALL_CORES = range(2, 17)


@pytest.mark.parametrize("cores", ALL_CORES)
@pytest.mark.parametrize("count", range(1, 9))
def test_what_the_specification_promises_beside_a_long_run_of_somebody_else(count, cores):
    long, live, short = play(count, cores, Run("A", "long", 0), Run("B", "live", 1, 100), Run("C", "short", 1, 60), until=250)
    assert begins_at_once(long)
    assert begins_at_once(short) == (count >= 3)
    assert begins_at_once(live) == (count >= 4)
    for run in (live, short):
        assert run.began is not None or run.job.waits_for is WaitsFor.EMULATOR
    impedance = play(count, cores, Run("A", "long", 0), Run("k", IMPEDANCE, 1, 60), until=100)[1]
    assert begins_at_once(impedance) == (count >= 2)
    qualification = play(count, cores, Run("A", "long", 0), Run("D", "qualification", 1, 120), until=100)[1]
    assert begins_at_once(qualification) == (count >= 2)


@pytest.mark.parametrize("cores", (2, 4, 8, 11, 16))
@pytest.mark.parametrize(("count", "longs_that_work", "own_live_works"), [
    (1, 1, False), (2, 1, False), (3, 1, False), (4, 1, False), (5, 1, True), (6, 1, True), (7, 2, True), (8, 3, True)])
def test_ceilings_of_one_member_leave_a_place_for_his_live_view_and_for_others(count, longs_that_work, own_live_works, cores):
    runs = [Run("A", "long", 0) for _ in range(4)]
    live = Run("A", "live", 1, 50)
    machine = Machine(count, cores, [*runs, live]).play(200)
    placed = [run for run in runs if run.job.place is not None]
    assert len(placed) == longs_that_work
    assert begins_at_once(live) == own_live_works
    waiting = WaitsFor.EMULATOR if count == 1 else WaitsFor.MEMBER
    assert {run.job.waits_for for run in runs if run not in placed} == {waiting}
    if not own_live_works:
        assert live.job.waits_for is waiting
    free = [place for place in machine.places if "live" in place.serves and place not in {run.job.place for run in placed}]
    assert len(free) >= (count > 3)


def test_long_runs_of_all_members_together_leave_a_place_for_live_views():
    runs = play(7, 16, *(Run(who, "long", 0) for who in "ABCD"), Run("E", "live", 1, 50), until=100)
    assert [run.job.waits_for for run in runs[:4]] == [None, None, None, WaitsFor.EMULATOR]
    assert begins_at_once(runs[4])


@pytest.mark.parametrize("late", (("short", "live"), ("live", "short")))
@pytest.mark.parametrize(("count", "cores"), [(6, 8), (7, 4), (7, 8), (7, 11), (8, 11)])
def test_a_short_run_never_keeps_a_live_view_waiting_while_a_place_is_free(count, cores, late):
    """D14, T1: in both orders of arrival, with a short run that calculates for long."""
    need = {"short": 600, "live": 300}
    for before, who in ((["A", "A"], "A"), (["A", "B", "C"], "D")):
        runs = play(count, cores, *(Run(name, "long", 0) for name in before),
                    *(Run(who, kind, 1 + index, need[kind]) for index, kind in enumerate(late)), until=100)
        assert all(begins_at_once(run) for run in runs[len(before):])


def test_a_short_run_borrows_a_place_for_long_runs_only_while_nobody_waits_for_it():
    slow, short = play(5, 8, Run("A", "short", 0), Run("B", "short", 1, 10), until=50)
    assert begins_at_once(slow) and begins_at_once(short)
    runs = play(5, 8, Run("A", "short", 0), *(Run(who, "live", 0) for who in "ABC"), Run("E", "live", 1), Run("D", "short", 2, 10), until=50)
    assert runs[-1].began is None and runs[-1].job.waits_for is WaitsFor.EMULATOR


def test_full_queue_updates_order_when_capacity_returns():
    scheduler = Machine(7, 16, []).scheduler
    jobs = [Job(f"project-{index}", Kind.SHORT, index) for index in range(100)]
    for job in reversed(jobs):
        scheduler.enter(job)
    assert scheduler.update([], 100) == []
    assert [job.waits_for for job in jobs] == [WaitsFor.EMULATOR] * len(jobs)
    assert [job.ahead for job in jobs] == list(range(len(jobs)))
    assert scheduler.update(scheduler.places, 101) == jobs[:5]
    assert jobs[5].waits_for is WaitsFor.EMULATOR
    scheduler.leave(jobs[0])
    assert scheduler.update(scheduler.places, 102) == [jobs[5]]


def test_a_short_run_borrows_no_place_that_its_member_needs_for_a_live_view():
    """D14, T1, when the place for short runs is taken by somebody else."""
    runs = play(7, 16, Run("A", "long", 0), Run("A", "long", 0), Run("B", "short", 1), Run("A", "short", 2), Run("A", "live", 5), until=50)
    assert runs[3].began is None and runs[3].job.waits_for is WaitsFor.EMULATOR
    assert begins_at_once(runs[4])


@pytest.mark.parametrize(("count", "cores", "at_once"), [(7, 4, False), (6, 9, False), (6, 10, True), (7, 10, False), (7, 11, True), (8, 11, False), (8, 12, True)])
def test_impedance_and_a_qualification_work_together_from_seven_cores_more_than_long_places_on(count, cores, at_once):
    """D14, T3."""
    impedance, qualification = play(count, cores, Run("k", IMPEDANCE, 0, 120), Run("D", "qualification", 1, 120), until=300)
    assert begins_at_once(impedance)
    assert begins_at_once(qualification) == at_once
    assert qualification.began <= 121
    machine = Machine(count, cores, [Run("k", IMPEDANCE, 0, 120), Run("D", "qualification", 1, 120)]).play(60)
    assert machine.runs[1].job.waits_for is (None if at_once else WaitsFor.IMPEDANCE)


@pytest.mark.parametrize(("cores", "waits"), [(2, True), (4, True), (6, True), (7, True), (8, False), (11, False), (16, False)])
def test_a_qualification_waits_only_while_too_many_live_views_are_on(cores, waits):
    runs = play(7, cores, *(Run(who, "live", 0, 200) for who in "ABC"), Run("D", "qualification", 1, 120), until=150)
    assert begins_at_once(runs[3]) != waits
    if waits:
        assert runs[3].job.waits_for is WaitsFor.LIVE


@pytest.mark.parametrize("mode", ["coupled", "network"])
@pytest.mark.parametrize("duration", [1_000_000, 60_000_000_000])
def test_experiment_without_pause_protocol_uses_a_fixed_processor(mode, duration):
    from tracecad.firmware.worker import _job_of

    job = _job_of({"kind": "experiment", "work": None, "submitted": 0,
                   "scenario": {"end_ns": duration, mode: {"id": "example"}}})
    machine = Machine(4, 4, [])
    scheduler, places = machine.scheduler, set(machine.places)
    scheduler.enter(job)
    assert scheduler.update(places, 0) == [job]
    qualification = Job("B", Kind.QUALIFICATION, 1)
    scheduler.enter(qualification)
    assert scheduler.update(places, 1) == []
    assert scheduler.may_work(job, 2)
    assert job.turn is None
    scheduler.leave(job)
    assert scheduler.update(places, 3) == [qualification]


def test_a_live_view_that_would_be_too_many_waits_until_the_qualification_ends():
    qualification, live = play(7, 5, Run("D", "qualification", 0, 100), Run("A", "live", 1, 50), until=90)
    assert live.job.waits_for is WaitsFor.QUALIFICATION
    qualification, live = play(7, 5, Run("D", "qualification", 0, 100), Run("A", "live", 1, 50))
    assert qualification.ended <= live.began <= qualification.ended + AT_ONCE


@pytest.mark.parametrize("cores", ALL_CORES)
def test_long_and_short_runs_stand_still_for_a_qualification_and_go_on_after_it(cores):
    runs = [Run("A", "long", 0), Run("B", "long", 0), Run("C", "short", 0), Run("D", "qualification", 90, 60)]
    machine = Machine(7, cores, runs).play(120)
    assert begins_at_once(runs[3])
    may_work = min(1, beside_a_qualification(cores))
    assert [run.works for run in runs[:3]] == [False, False, may_work == 1]
    assert machine.most_beside == may_work
    if not runs[2].works:
        assert runs[2].job.waits_for is WaitsFor.QUALIFICATION
    assert {run.job.waits_for for run in runs[:2]} == {WaitsFor.TURN}
    machine.play(155)
    assert runs[2].works and any(run.works for run in runs[:2])
    assert runs[3].pauses == 0


@pytest.mark.parametrize("cores", (6, 10, 12, 16, 32))
def test_no_long_run_works_beside_a_qualification_however_large_the_machine_is(cores):
    longs = [Run("A", "long", 0), Run("A", "long", 0), Run("B", "long", 0)]
    live, short = Run("C", "live", 0), Run("D", "short", 0)
    first, second = Run("E", "qualification", 90, 60), Run("F", "qualification", 91, 60)
    machine = Machine(8, cores, [*longs, live, short, first, second])
    working_before = min(3, cores - 4)

    def play_until(condition):
        while not condition():
            assert machine.now < 400
            machine.play(machine.now + 0.25)

    machine.play(89)
    assert sum(run.works for run in longs) == working_before
    for qualification in (first, second):
        play_until(lambda run=qualification: run.began is not None)
        machine.play(machine.now + 30)
        assert not any(run.works for run in longs)
        assert {run.job.waits_for for run in longs} == {WaitsFor.TURN}
        assert live.works and not live.pauses
        assert short.works == (cores > 6)
        play_until(lambda run=qualification: run.ended is not None)
        machine.play(machine.now + 0.5)
        assert sum(run.works for run in longs) >= 1
        if qualification is first:
            assert second.began is None
    assert begins_at_once(first)
    if cores > 6:
        assert not short.pauses


@pytest.mark.parametrize("cores", (6, 10, 12, 16, 32))
def test_a_qualification_begins_only_when_every_long_run_has_confirmed_its_pause(cores):
    machine = Machine(7, cores, [])
    scheduler, ready = machine.scheduler, set(machine.places)
    longs = [Job("A", Kind.LONG, 0), Job("A", Kind.LONG, 0), Job("B", Kind.LONG, 0)]
    qualification, late = Job("C", Kind.QUALIFICATION, 1), Job("D", Kind.LONG, 3)
    for run in longs:
        scheduler.enter(run)
    assert set(scheduler.update(ready, 0)) == set(longs)
    scheduler.enter(qualification)
    for confirmed in longs:
        assert scheduler.update(ready, 1) == []
        assert not any(scheduler.may_work(run, 1) for run in longs)
        scheduler.stands_still(confirmed)
    assert scheduler.update(ready, 2) == [qualification]
    scheduler.leave(longs.pop())
    scheduler.enter(late)
    assert scheduler.update(ready, 3) == [] and late.place is not None and late.waits_for is WaitsFor.TURN
    scheduler.leave(qualification)
    assert scheduler.update(ready, 4) == [late]
    assert all(scheduler.may_work(run, 4) for run in longs)


def test_a_qualification_begins_only_when_the_pause_of_others_is_confirmed():
    machine = Machine(7, 4, [])
    scheduler, ready = machine.scheduler, set(machine.places)
    short, qualification = Job("A", Kind.SHORT, 0), Job("B", Kind.QUALIFICATION, 1)
    scheduler.enter(short)
    assert scheduler.update(ready, 0) == [short]
    scheduler.enter(qualification)
    assert scheduler.update(ready, 1) == []
    assert scheduler.may_work(short, 1, can_pause=False)
    scheduler.stands_still(short)  # Of an older pause.
    assert scheduler.update(ready, 1.1) == []
    for now in (2, 50, 600):
        assert not scheduler.may_work(short, now)
        assert scheduler.update(ready, now) == []
    scheduler.stands_still(short)
    assert scheduler.update(ready, 601) == [qualification]


def test_a_place_that_does_not_answer_holds_up_nobody_else():
    scheduler = Machine(7, 16, []).scheduler
    dead, *living = scheduler.places
    runs = [Job("A", Kind.LONG, 0), Job("B", Kind.LIVE, 1), Job("C", Kind.SHORT, 2)]
    for run in runs:
        scheduler.enter(run)
    assert scheduler.update(living, 3) == runs
    assert dead not in {run.place for run in runs}


def test_page_and_agent_of_one_member_share_his_ceilings():
    scheduler = Machine(7, 16, []).scheduler
    runs = [Job("A", Kind.LONG, 0), Job("A", Kind.LONG, 1, source="agent"), Job("A", Kind.LONG, 2, source="agent")]
    for run in runs:
        scheduler.enter(run)
    assert scheduler.update(scheduler.places, 3) == runs[:2]
    assert runs[2].waits_for is WaitsFor.MEMBER


def test_waiting_runs_know_how_many_go_first():
    scheduler = Machine(7, 16, []).scheduler
    runs = [Job(who, Kind.QUALIFICATION, at) for at, who in enumerate("ABC")]
    for run in reversed(runs):
        scheduler.enter(run)
    scheduler.update(scheduler.places, 5)
    assert runs[0].place is not None
    assert [run.ahead for run in runs[1:]] == [0, 1]
    scheduler.leave(runs[1])
    scheduler.update(scheduler.places, 6)
    assert runs[2].ahead == 0


@pytest.mark.parametrize("reverse", [True, False])
def test_mixed_three_seat_pool_does_not_strand_short_runs(reverse):
    scheduler = Machine(3, 8, []).scheduler
    shared_kind, short_only, _ = scheduler.places
    jobs = [Job("A", Kind.SHORT, 0, eligible=(shared_kind,)), Job("B", Kind.SHORT, 0, eligible=(short_only,))]
    for job in reversed(jobs) if reverse else jobs:
        scheduler.enter(job)
    assert set(scheduler.update(scheduler.places, 1)) == set(jobs)
    assert [job.place for job in jobs] == [shared_kind, short_only]


def test_queue_position_counts_only_jobs_competing_for_the_same_places():
    scheduler = Machine(6, 8, []).scheduler
    a, b = scheduler.places[:2]
    jobs = [Job("member", Kind.LONG, index, eligible=eligible)
            for index, eligible in enumerate([(a,), (b,), (), (a, b), (b,)])]
    for job in jobs:
        scheduler.enter(job)
    scheduler.update([], 5)
    assert [job.ahead for job in jobs] == [0, 0, 0, 2, 2]


def test_a_free_place_goes_to_the_member_who_has_fewest():
    scheduler = Machine(8, 16, []).scheduler
    first, second, other = Job("A", Kind.LONG, 0), Job("A", Kind.LONG, 1), Job("B", Kind.LONG, 2)
    for run in (first, second, other):
        scheduler.enter(run)
    assert scheduler.update(scheduler.places[:2], 3) == [first, other]


def test_all_places_of_a_member_count_when_he_waits_for_one_more():
    runs = play(7, 16, Run("A", "long", 0), Run("A", "long", 0), Run("C", "live", 0, 30), Run("D", "live", 0),
                Run("A", "live", 5), Run("B", "live", 6), until=100)
    assert runs[5].began is not None and runs[4].began is None


@pytest.mark.parametrize("count", (1, 2))
def test_with_one_or_two_places_long_runs_begin_last(count):
    first, long, short = play(count, 8, Run("A", "short", 0, 30), Run("B", "long", 1), Run("C", "short", 2, 10), until=100)
    assert first.began < short.began < long.began


def test_long_runs_take_turns_when_processors_are_short():
    runs = play(7, 4, *(Run(who, "long", 0) for who in "ABC"), until=600)
    assert all(run.began <= 62 for run in runs)
    assert all(run.pauses for run in runs)
    assert max(run.work for run in runs) - min(run.work for run in runs) <= 65


def test_only_long_runs_pause_and_only_for_the_qualification_when_the_machine_has_processors_for_all():
    longs = [Run(who, "long", 0) for who in "ABC"]
    others = [Run("D", "live", 0), Run("E", "short", 0), Run("k", IMPEDANCE, 5, 60)]
    qualification = Run("F", "qualification", 5, 100)
    play(7, 11, *longs, *others, qualification, until=300)
    assert all(begins_at_once(run) for run in [*longs, *others, qualification])
    assert [run.pauses for run in [*longs, *others, qualification]] == [1, 1, 1, 0, 0, 0, 0]


@pytest.mark.parametrize("cores", (2, 4, 6, 8, 10, 11, 16))
def test_six_kinds_of_work_in_every_order_of_arrival(cores):
    kinds = {"live": 40, "long": 90, "short": 30, "qualification": 40, IMPEDANCE: 30}
    for order in itertools.permutations(kinds):
        runs = [Run(f"{kind}-member", kind, index * 0.5, kinds[kind]) for index, kind in enumerate(order)]
        Machine(7, cores, runs).play(330)
        assert all(run.ended is not None for run in runs), order


@pytest.mark.parametrize("cores", (4, 8, 16))
def test_qualifications_and_impedance_alternate(cores):
    qualifications = [Run("Q", "qualification", 0, 20) for _ in range(4)]
    impedances = [Run("k", IMPEDANCE, 0, 20) for _ in range(4)]
    play(7, cores, *qualifications, *impedances, until=700)
    order = "".join(run.kind[0] for run in sorted(qualifications + impedances, key=lambda run: run.began))
    assert cores == 16 or order in ("qiqiqiqi", "iqiqiqiq")


@pytest.mark.parametrize("count", (1, 2, 3, 4, 5, 6, 7, 8))
@pytest.mark.parametrize("cores", (2, 5, 8, 11, 16))
def test_every_run_of_a_random_day_ends_and_the_rules_hold(count, cores):
    chance = random.Random(count * 100 + cores)
    for _ in range(3):
        runs = [Run(chance.choice("ABCD"), "long", chance.randrange(100), chance.choice((30, 90, 200))) for _ in range(chance.randrange(1, 5))]
        runs += [Run(chance.choice("ABCDEF"), "short", chance.randrange(200), chance.randrange(2, 30)) for _ in range(5)]
        runs += [Run(chance.choice("DEF"), "live", chance.randrange(200), 40) for _ in range(3)]
        runs += [Run("k", IMPEDANCE, chance.randrange(200), chance.randrange(2, 60)) for _ in range(3)]
        runs += [Run(chance.choice("AF"), "qualification", chance.randrange(200), chance.randrange(5, 60)) for _ in range(3)]
        Machine(count, cores, runs).play(3000)
        assert all(run.ended is not None for run in runs)
