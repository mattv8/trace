"""Abrupt events are located more closely than the solver's largest step."""

import math
import random
import shutil
from bisect import bisect_right
from itertools import pairwise

import pytest
from coupling_fixtures import (
    InvertingGuest,
    coupling,
    flipping_level,
    later_edges,
    network,
    schmitt_design,
)

from tracecad.sim.firmware import circuit as circuit_module
from tracecad.sim.firmware.circuit import BenchCircuit
from tracecad.sim.firmware.history import (
    GuestRun,
    Observation,
    PadChange,
    first_difference,
)
from tracecad.sim.firmware.locate import (
    MOST_SOLUTIONS,
    MOST_STOPS,
    Locator,
    SolverFailure,
)
from tracecad.sim.firmware.loop import Limits, close

STEP = 1.0


class FlippingSolver:
    """The step rules of ngspice (dctran.c) without a circuit.

    It proposes twice its last step, up to the largest one. A breakpoint cuts the step to land there, and the next one
    is a tenth of what was proposed before, or of the way to the next breakpoint. A step that contains an event is
    rejected, and the event then happens at the start of the retry, which keeps this share of the length.
    """

    def __init__(self, *events, horizon=100.0, edges=(), largest=STEP, follows_stops=True, equalizes=True, retry=1 / 8):
        self.events, self.horizon, self.edges, self.largest = sorted(events), horizon, edges, largest
        self.follows_stops, self.equalizes, self.retry = follows_stops, equalizes, retry
        self.calls, self.flips = [], []

    def __call__(self, stops):
        self.calls.append(tuple(stops))
        if stops and not self.follows_stops:
            raise SolverFailure("timestep too small")
        assert all(0 < stop < self.horizon for stop in stops)
        breaks = sorted({*stops, *self.edges, self.horizon})
        times, proposed, uncut, self.flips = [0.0], self.largest / 20, self.largest, []
        while times[-1] < self.horizon:
            now = times[-1]
            landing = breaks[bisect_right(breaks, now)]
            tried = min(proposed, 0.1 * min(uncut, landing - now)) if now in breaks else min(proposed, self.largest)
            if now + tried > landing:
                uncut, tried = tried, landing - now
            elif self.equalizes and now + 1.9 * tried > landing:
                uncut, tried = tried, (landing - now) / 2
            end = landing if tried == landing - now else now + tried
            hit = [event for event in self.events[len(self.flips):] if event <= end]
            if hit:
                self.flips += [now] * len(hit)
                end = now + self.retry * tried
            proposed = 2 * (end - now)
            times.append(end)
        return Observation((), times=tuple(times))

    def errors(self):
        """How much too early each event happened."""
        return [event - flip for event, flip in zip(self.events, self.flips, strict=True)]


def locator(tolerance_s=0.04, step_s=STEP, closest_s=1e-9, **options):
    return Locator(step_s, tolerance_s, closest_s, **options)


def search(solver, tolerance_s=0.04, **options):
    return locator(tolerance_s).observe(solver, **options)


def test_stops_over_a_rejected_step_locate_its_event():
    solver = FlippingSolver(41.37)
    solver(())
    assert abs(solver.flips[0] - 41.37) > 0.1
    solver.calls.clear()
    observation = search(solver)
    assert len(solver.calls) == 3
    assert observation.resolution_s == STEP / 256
    assert 0 <= 41.37 - solver.flips[0] <= observation.resolution_s


@pytest.mark.parametrize("event", [41.0, 41.0625, 41.07, 41.123, 41.374999, 41.5])
def test_event_at_or_beside_a_stop_is_located_too(event):
    solver = FlippingSolver(event)
    observation = search(solver)
    assert 0 <= event - solver.flips[0] <= observation.resolution_s


@pytest.mark.parametrize("moved", [-1.5e-3, 1.5e-3])
def test_event_that_moves_a_little_with_the_stops_is_located_too(moved):
    """Stops change the solution a little, so an event can leave the step in which it was seen before."""
    class Moving(FlippingSolver):
        def __call__(self, stops):
            self.events = [first + moved * len(self.calls)]
            return super().__call__(stops)

    for first in (41 + index / 97 for index in range(97)):
        solver = Moving()
        assert search(solver).resolution_s == STEP / 256
        assert 0 <= solver.errors()[0] <= STEP / 256
        assert len(solver.calls) <= 3


def test_event_that_only_shows_beside_other_stops_is_located_too():
    """The first look can step over an event. When stops elsewhere reveal it, it gets as many passes as the others."""
    class Late(FlippingSolver):
        def __call__(self, stops):
            self.events = (41.37, 70.81) if stops else (41.37,)
            return super().__call__(stops)

    solver = Late()
    observation = search(solver)
    assert [0 <= error <= STEP / 256 for error in solver.errors()] == [True, True]
    assert observation.resolution_s == STEP / 256
    assert len(solver.calls[-1]) < 100


def test_steps_that_turn_out_harmless_do_not_use_up_the_budget():
    """The first look shows far more rejected steps than there are events. Most are gone beside a few stops."""
    class Harmless(FlippingSolver):
        def __call__(self, stops):
            harmless = [event for event in (5.3 + 0.7 * k for k in range(130)) if not any(abs(stop - event) < STEP for stop in stops)]
            self.events = sorted([*harmless, 97.37])
            return super().__call__(stops)

    solver = Harmless()
    assert search(solver).resolution_s == STEP / 256
    assert solver.events == [97.37]
    assert 0 <= solver.errors()[0] <= STEP / 256
    assert len(solver.calls[-1]) < MOST_STOPS


def test_events_that_never_end_are_admitted():
    class Endless(FlippingSolver):
        def __call__(self, stops):
            self.events = [40.37 + 2 * k for k in range(len(self.calls) + 1)]
            return super().__call__(stops)

    solver = Endless()
    assert search(solver).resolution_s == STEP
    assert max(solver.errors()) > STEP / 256
    assert len(solver.calls) == MOST_SOLUTIONS


def test_stops_are_where_the_deck_says():
    """A deck that writes few digits moves its stops. They still have to be recognized as such."""
    solver = FlippingSolver(41.37)
    observation = locator(written=lambda moment: round(moment, 3)).observe(solver)
    assert all(stop == round(stop, 3) for stop in solver.calls[-1])
    assert observation.resolution_s == STEP / 256
    assert 0 <= solver.errors()[0] <= STEP / 256 + 1e-3


@pytest.mark.parametrize("seed", range(50))
def test_random_loops_stay_inside_the_budget_and_their_stated_resolution(seed):
    """Events and answers at random places, round after round: every stated resolution is true for every event."""
    draw = random.Random(seed)
    searching = locator(draw.choice((0.5, 0.04, 1e-3)))
    rules = {"equalizes": draw.random() < 0.5, "retry": draw.choice((1 / 8, 1 / 64, 0.2))}
    events = [draw.uniform(0.2, 99.99) for _ in range(draw.choice((1, 5, 40, 150)))]
    answers, changed, stops = [], 0.0, ()
    for _ in range(4):
        solver = FlippingSolver(*events, edges=tuple(answers), **rules)
        observation = searching.observe(solver, scheduled_s=answers, changed_s=changed)
        assert max(map(len, solver.calls)) <= MOST_STOPS
        assert [stop for stop in solver.calls[-1] if stop < changed] == [stop for stop in stops if stop < changed]
        stops = solver.calls[-1]
        assert 0 <= min(solver.errors()) <= max(solver.errors()) <= observation.resolution_s + 1e-9
        assert observation.resolution_s < STEP or len(events) > 5
        changed = min(draw.choice(events) + draw.uniform(1e-3, 0.5), 99.5)
        answers = [*(answer for answer in answers if answer < changed), changed]


def test_search_is_bounded_when_the_tolerance_is_out_of_reach():
    solver = FlippingSolver(41.37)
    assert search(solver, tolerance_s=1e-9).resolution_s == STEP / 4096
    assert len(solver.calls) <= 4
    assert 0 <= 41.37 - solver.flips[0] <= STEP / 4096


def test_stops_keep_their_distance():
    """A pad cannot repeat its state faster than its own edge. Then the resolution is what it is, and is said to be too coarse."""
    solver = FlippingSolver(41.37)
    observation = locator(1e-3, closest_s=0.01).observe(solver)
    assert min(later - earlier for earlier, later in pairwise(solver.calls[-1])) >= 0.01 / 2
    assert observation.resolution_s == STEP / 16
    assert observation.coarse_from_s == 0
    assert 0 <= solver.errors()[0] <= STEP / 16


def test_finer_solver_divides_every_step_of_the_other_one():
    """After an edge both would take the same short steps, and the finer one could not show what they miss."""
    leader, follower = locator(0.5), locator(0.5, STEP / 4)
    first = leader.observe(FlippingSolver(41.37, edges=[20.0]), scheduled_s=[20.0])
    follower.start_from(leader)
    solver = FlippingSolver(41.37, edges=[20.0], largest=STEP / 4)
    finer = follower.observe(solver, scheduled_s=[20.0])
    steps = [(start, end) for start, end in pairwise(first.times) if STEP / 16 < end - start < 0.999 * STEP]
    assert len(steps) > 5
    for start, end in steps:
        assert max(later - earlier for earlier, later in pairwise(finer.times) if start <= earlier < end) <= (end - start) / 3.9


def test_smooth_solution_is_solved_once():
    solver = FlippingSolver()
    assert search(solver).resolution_s == 0
    assert solver.calls == [()]


def test_scheduled_edges_need_no_search():
    solver = FlippingSolver(edges=[41.4])
    assert search(solver, scheduled_s=[41.4]).resolution_s == 0
    assert solver.calls == [()]


def test_coarse_solution_stays_when_the_solver_cannot_follow_the_stops():
    solver = FlippingSolver(41.37, follows_stops=False)
    observation = search(solver)
    assert len(solver.calls) == 2
    assert observation.times == solver(()).times
    assert observation.resolution_s == STEP


def test_mistake_in_the_circuit_is_not_taken_for_a_solver_failure():
    def solve(stops):
        if stops:
            raise ValueError("pad states must be further apart than the edge")
        return FlippingSolver(41.37)(stops)

    with pytest.raises(ValueError, match="further apart"):
        search(solve)


def test_step_that_is_fine_enough_needs_no_search():
    solver = FlippingSolver(41.37)
    assert search(solver, tolerance_s=10.0).resolution_s == STEP
    assert solver.calls == [()]


def test_what_is_certain_is_solved_in_the_same_way_in_the_next_round():
    """The guest answers an event after a while. Everything before its answer must repeat to the last bit."""
    searching, answer = locator(), 41.38
    first = searching.observe(FlippingSolver(41.37, 60.81))
    solver = FlippingSolver(41.37, 55.55, edges=[answer])
    second = searching.observe(solver, scheduled_s=[answer], changed_s=answer)
    certain = [time for time in first.times if time < solver.flips[0] + 1e-6]
    assert list(second.times[:len(certain)]) == certain
    assert all(40 < stop < answer or 54 < stop < 57 for stop in solver.calls[-1])
    assert 0 <= 55.55 - solver.flips[1] <= second.resolution_s


def test_same_round_again_needs_no_search():
    searching = locator()
    first = searching.observe(FlippingSolver(41.37))
    solver = FlippingSolver(41.37)
    again = searching.observe(solver, changed_s=math.inf)
    assert len(solver.calls) == 1
    assert (again.times, again.resolution_s) == (first.times, first.resolution_s)


def test_loop_that_follows_another_one_starts_with_its_stops():
    leader, follower = locator(), locator()
    first = leader.observe(FlippingSolver(41.37))
    follower.start_from(leader)
    solver = FlippingSolver(41.37)
    again = follower.observe(solver)
    assert len(solver.calls) == 1
    assert (again.times, again.resolution_s) == (first.times, first.resolution_s)
    follower.observe(solver, changed_s=10.0)
    assert solver.calls[1] == ()  # From the second round on, only what is certain keeps its stops.


def test_first_events_are_located_when_there_are_too_many():
    """The first events are the next to become certain, so they get the stops."""
    events = [3.37 + 3 * k for k in range(300)]
    solver = FlippingSolver(*events, horizon=910)
    observation = search(solver)
    errors = [event - flip for event, flip in zip(events, solver.flips, strict=True)]
    assert len(solver.calls[-1]) <= MOST_STOPS
    assert max(errors[:50]) <= STEP / 256
    assert max(errors[-50:]) > STEP / 4
    assert observation.resolution_s == STEP  # Not every event is located, so the bound stays the solver's own step.


def test_windows_of_close_events_do_not_crowd_the_stops():
    solver = FlippingSolver(41.37, 42.12)
    search(solver)
    assert min(later - earlier for earlier, later in pairwise(solver.calls[-1])) >= STEP / 520


TURN_ON = 0.1


def comparator_edge():
    final, tau = network(1, 0)
    return TURN_ON + tau * math.log(final / (final - flipping_level(0)))


def rising_edge(step_s, tolerance_s, design=None):
    turn_on = GuestRun((PadChange(0, 18, "0", "N"), PadChange(round(TURN_ON * 1e9), 18, "1", "N")))
    circuit = BenchCircuit(design or schmitt_design(step_s), coupling(tolerance_s=tolerance_s), "nominal")
    observation = circuit.solve(turn_on, ())
    edge = next(item for item in observation.view.exchanges if item.event.channel == "gpio34" and item.event.at_ns)
    assert edge.event.value == 1
    return observation, edge.time_s


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("step_s", [1e-4, 5e-5])
def test_comparator_with_hysteresis_matches_its_closed_form(step_s):
    observation, edge_s = rising_edge(step_s, tolerance_s=1e-6)
    assert 0 < observation.resolution_s <= 1e-7
    assert edge_s == pytest.approx(comparator_edge(), abs=2e-7)
    assert len(observation.times) < 1.2 * 0.15 / step_s + 1000


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_other_pads_of_the_bench_do_not_limit_the_stops():
    """A slow pad of the bench cannot hold stops closer than its own edge, so the chip's pads take them."""
    design = schmitt_design(5e-5)
    design["simulation_spec"]["testbenches"][0]["pads"] = [{
        "id": "jig", "net": "3V3", "supply_net": "3V3", "high_ohm": 1.0, "low_ohm": 1.0, "edge_s": 1e-4,
        "states": [{"time_s": 0.0, "level": "Z"}]}]
    observation, edge_s = rising_edge(5e-5, tolerance_s=1e-6, design=design)
    assert observation.resolution_s <= 1e-7
    assert edge_s == pytest.approx(comparator_edge(), abs=2e-7)


PULSE = {"kind": "pulse", "low": 0, "width_s": 4e-4, "period_s": 1e-3, "rise_s": 1e-6, "fall_s": 1e-6}
CONTACT = {"closed_s": [[k * 0.01 + 0.002, k * 0.01 + 0.007] for k in range(14)], "closed_ohm": 0.1, "open_ohm": 1e6,
           "transition_s": 1e-6}


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("series", [{}, {"contact": CONTACT}], ids=["clock", "bouncing contact"])
def test_declared_edges_leave_the_stops_to_the_events(series):
    """A clock, a pulsed load and a bouncing contact have hundreds of edges, all of them known beforehand."""
    design = schmitt_design(5e-5)
    design["components"] += [{"ref": "R9", "value": "1k", "pins": {"1": "CLOCK", "2": "GND"}}]
    design["simulation_spec"]["bindings"]["R9"] = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
    bench = design["simulation_spec"]["testbenches"][0]
    bench["sources"].append({"id": "clock", "net": "CLOCK", "value": 1.0, "resistance_ohm": 10.0, **series, **PULSE})
    bench["loads"] = [{"net": "3V3", "current": {**PULSE, "value": 0.01, "knee_v": 0.5}}]
    observation, edge_s = rising_edge(5e-5, tolerance_s=1e-6, design=design)
    assert observation.resolution_s <= 1e-7
    assert edge_s == pytest.approx(comparator_edge(), abs=2e-7)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_pad_without_room_for_stops_keeps_the_coarse_solution(monkeypatch):
    monkeypatch.setattr(circuit_module, "MOST_PAD_STATES", 10)
    observation, edge_s = rising_edge(5e-5, tolerance_s=1e-6)
    assert observation.resolution_s == 5e-5
    assert edge_s == pytest.approx(comparator_edge(), abs=5e-5)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_plain_solution_misses_the_comparator_edge():
    """Why the search exists."""
    steps = (2e-4, 1.7e-4, 1.3e-4)
    found = [rising_edge(step_s, tolerance_s=1e-2) for step_s in steps]
    assert [observation.resolution_s for observation, _ in found] == list(steps)
    assert max(abs(edge_s - comparator_edge()) for _, edge_s in found) > 1e-5


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_every_edge_of_a_loop_that_answers_at_once_matches_the_closed_form():
    """Half a microsecond after each comparator edge the chip turns the drive around: 15 edges, each causing the next."""
    chip = coupling(tolerance_s=2e-6)
    circuit, follower = (BenchCircuit(schmitt_design(5e-5, duration_s=0.12), chip, "nominal") for _ in range(2))
    guest = InvertingGuest(boot_ns=10_000_000, latency_ns=500, horizon_ns=120_000_000)
    closure = close(guest, circuit, Limits(horizon_ns=120_000_000, until_ns=120_000_000, ends_ns=120_000_000, tolerance_ns=2000, rounds=100, events=1000, emulated_ns=10**12))
    edges = [event.at_ns / 1e9 for event in closure.shown_inputs if event.channel == "gpio34" and event.at_ns]
    answers = [change.at_ns / 1e9 for change in closure.run.pads if change.drive != "Z"][1:]
    assert len(edges) == 15
    assert answers == pytest.approx([edge + 5e-7 for edge in edges], abs=1e-9)
    # The comparator starts at its unstable balance, so its state is only known from the first full swing on.
    # Its finite gain leaves 33 uV open, 0.5 us on this ramp, and ngspice 45 and 47 leave that band at different ends.
    assert edges[3:] == pytest.approx(later_edges(edges[2], answers[2:-1]), abs=2e-6)
    # Solved from scratch, a coarse first look would reach the answer before the comparator has flipped.
    follower.follow(circuit)
    assert first_difference(closure.inputs, follower.solve(closure.run, closure.inputs).events, 2000) is None
