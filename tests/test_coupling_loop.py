"""The causal fixed point on exact event maps whose solution is known in closed form."""

from dataclasses import replace
from itertools import pairwise

import pytest

from tracecad.sim.firmware.history import (
    GuestRun,
    InputEvent,
    Observation,
    PadChange,
    first_difference,
    history_digest,
    shifts,
)
from tracecad.sim.firmware.loop import GuestFailure, HistoryChanged, Limits, close

HORIZON_NS = 1_000_000
LIMITS = Limits(horizon_ns=HORIZON_NS, until_ns=HORIZON_NS, ends_ns=HORIZON_NS, tolerance_ns=10, rounds=200, events=1000, emulated_ns=10**12)


def pad(at_ns, drive, gpio=18):
    return PadChange(at_ns, gpio, drive, "N")


def level(at_ns, value, channel="gpio34"):
    return InputEvent(at_ns, channel, value)


class Inverter:
    """A guest that drives the opposite of its input a fixed latency after every input event."""

    idle = GuestRun(pads=(pad(0, "Z"),))

    def __init__(self, latency_ns=100):
        self.latency_ns = latency_ns
        self.histories = []

    def run(self, inputs):
        self.histories.append(inputs)
        pads = [pad(0, "Z")]
        for event in inputs:
            at_ns = event.at_ns + self.latency_ns
            if at_ns < HORIZON_NS:
                pads.append(pad(at_ns, str(1 - event.value)))
        return GuestRun(pads=tuple(pads))


class Exact:
    """A circuit without a solver has no events to look for."""

    def follow(self, other):
        pass


class Delay(Exact):
    """A circuit whose input follows the pad after a fixed time."""

    def __init__(self, delay_ns=9_900):
        self.delay_ns = delay_ns
        self.solves = 0

    def solve(self, run, inputs):
        self.solves += 1
        events = [level(0, 0)]
        for change in run.pads:
            at_ns = change.at_ns + self.delay_ns
            if change.drive != "Z" and at_ns < HORIZON_NS and int(change.drive) != events[-1].value:
                events.append(level(at_ns, int(change.drive)))
        return Observation(events=tuple(events))


def test_oscillation_closes_on_its_exact_period():
    closure = close(Inverter(latency_ns=100), Delay(delay_ns=9_900), LIMITS)
    assert closure.unfinished is None
    assert [event.at_ns for event in closure.inputs] == list(range(0, HORIZON_NS, 10_000))
    assert [event.value for event in closure.inputs[:4]] == [0, 1, 0, 1]
    assert closure.observation.events == closure.inputs
    # One round per feedback generation plus the initial one, never one per time step.
    assert closure.rounds <= len(closure.inputs) + 1


def test_loop_that_starts_from_its_own_solution_needs_no_guest_run():
    closure = close(Inverter(), Delay(), LIMITS)
    guest = Inverter()
    again = close(guest, Delay(), LIMITS, start=closure)
    assert (again.inputs, again.run) == (closure.inputs, closure.run)
    assert (again.rounds, guest.histories) == (1, [])


def test_loop_that_starts_from_another_solution_finds_its_own():
    """The start only saves rounds. A circuit that is 50 ns slower per period keeps nothing but the first event."""
    start = close(Inverter(), Delay(delay_ns=9_900), LIMITS)
    seeded, plain = (close(Inverter(), Delay(delay_ns=9_950), LIMITS, start=start) for start in (start, None))
    assert seeded.unfinished is None
    assert (seeded.inputs, seeded.run) == (plain.inputs, plain.run)


@pytest.mark.parametrize("moved_ns, runs", [(1, 0), (6, 1), (10, 1)])
def test_guest_is_told_what_another_circuit_moves_by_less_than_the_tolerance(moved_ns, runs):
    """Found by the random campaign: a chip that switches a little later was accepted without running its firmware."""
    class Moved(Exact):
        def solve(self, run, inputs):
            return Observation((level(0, 0), level(100 + moved_ns, 1), level(700, 0)))

    guest = Inverter()
    inputs = (level(0, 0), level(100, 1), level(700, 0))
    start = replace(close(guest, Moved(), LIMITS), inputs=inputs, run=guest.run(inputs))
    guest.histories.clear()
    closure = close(guest, Moved(), LIMITS, start)
    assert [history[1].at_ns for history in guest.histories] == [100 + moved_ns] * runs
    # What it does then is the result, and the circuit is solved with that.
    assert closure.inputs[1].at_ns == 100 + moved_ns * runs
    assert (closure.run, closure.rounds) == (guest.run(closure.inputs), 1 + runs)


def test_guest_is_told_the_time_of_an_event_that_it_only_guessed():
    """Its first answer moves the second event by 7 ns, less than the tolerance. The firmware looks in between."""
    class Moving(Exact):
        def solve(self, run, inputs):
            answered = any(change.drive == "0" for change in run.pads)
            return Observation((level(0, 0), level(100, 1), level(500 + 7 * answered, 0)))

    class Looking(Inverter):
        def run(self, inputs):
            self.histories.append(inputs)
            fell_ns = next((event.at_ns for event in inputs if event.at_ns > 200), HORIZON_NS)
            answers = [pad(200, "0")] if any(event.value for event in inputs) else []
            return GuestRun(pads=(pad(0, "Z"), *answers, *([pad(600, "1")] if fell_ns > 503 else [])))

    closure = close(Looking(), Moving(), LIMITS)
    assert closure.inputs[-1].at_ns == 507
    assert closure.run.pads[-1] == pad(600, "1")


def test_loop_that_never_settles_far_below_the_tolerance_still_ends():
    """The solver moves an event by 3 ns from round to round. The tolerance is 10 ns."""
    class Noisy(Exact):
        solves = 0

        def solve(self, run, inputs):
            self.solves += 1
            return Observation((level(0, 0), level(500 + 3 * (self.solves % 2), 1)))

    circuit = Noisy()
    assert close(Inverter(), circuit, LIMITS).unfinished is None
    assert circuit.solves <= 4


def test_known_event_that_moved_before_a_new_one_is_not_lost():
    """Found by the random campaign: the known one stayed at its old time, after the new one, and fell out of the history."""
    class Certain(Exact):
        def solve(self, run, inputs):
            return Observation((level(0, 0), level(100, 1), level(595, 0), level(599, 1), level(700, 0)))

    guest = Inverter()
    closure = close(guest, Certain(), LIMITS)
    before = replace(closure, inputs=(level(0, 0), level(100, 1), level(602, 0)))
    again = close(guest, Certain(), LIMITS, replace(before, run=guest.run(before.inputs)))
    assert again.unfinished is None
    assert [(event.at_ns, event.value) for event in again.inputs] == [(0, 0), (100, 1), (595, 0), (599, 1), (700, 0)]


def test_event_that_does_not_come_leaves_the_others_of_its_nanosecond():
    """Found by the random campaign: all events of that nanosecond were taken back, and their return was a contradiction."""
    class Certain(Exact):
        def solve(self, run, inputs):
            return Observation((level(0, 0), level(0, 0, "gpio35"), level(100, 1), level(700, 0)))

    guest = Inverter()
    closure = close(guest, Certain(), LIMITS)
    inputs = (level(0, 0), level(0, 0, "gpio35"), level(100, 1), level(100, 1, "gpio35"), level(700, 0))
    again = close(guest, Certain(), LIMITS, replace(closure, inputs=inputs, run=guest.run(inputs)))
    assert again.unfinished is None
    assert again.inputs == closure.inputs


def test_every_run_starts_from_the_whole_history():
    guest = Inverter()
    close(guest, Delay(), LIMITS)
    assert len(guest.histories) >= 2
    for earlier, later in pairwise(guest.histories):
        assert later[:len(earlier)] == earlier


def test_changes_the_guest_does_not_answer_close_in_two_rounds():
    ramp = tuple(level(at_ns, value) for value, at_ns in enumerate(range(0, 900_000, 1000)))

    class Deaf(Inverter):
        def run(self, inputs):
            return self.idle

    class Ramp(Exact):
        def solve(self, run, inputs):
            return Observation(events=ramp)

    closure = close(Deaf(), Ramp(), LIMITS)
    assert closure.inputs == ramp
    assert closure.rounds == 2


def test_a_wrong_guess_is_withdrawn():
    """The circuit would raise its input twice, but the guest's first answer prevents the second time."""

    class Latch(Exact):
        def solve(self, run, inputs):
            stopped = next((change.at_ns for change in run.pads if change.drive == "0"), HORIZON_NS)
            events = [level(0, 1), level(300_000, 0), level(500_000, 1)]
            return Observation(events=tuple(e for e in events if e.at_ns <= stopped))

    closure = close(Inverter(latency_ns=1000), Latch(), LIMITS)
    assert closure.unfinished is None
    assert closure.inputs == (level(0, 1),)


def test_a_guess_that_breaks_the_guest_is_retried_without_it():
    class Fragile(Inverter):
        def run(self, inputs):
            if any(event.value == 7 for event in inputs):
                raise GuestFailure("unsupported input")
            return super().run(inputs)

    class Latch(Exact):
        def solve(self, run, inputs):
            stopped = any(change.drive == "0" for change in run.pads)
            return Observation(events=(level(0, 1),) if stopped else (level(0, 1), level(500_000, 7)))

    assert close(Fragile(), Latch(), LIMITS).inputs == (level(0, 1),)


def test_a_failure_on_the_committed_history_is_raised():
    class Broken(Inverter):
        def run(self, inputs):
            raise GuestFailure("no emulator")

    with pytest.raises(GuestFailure, match="no emulator"):
        close(Broken(), Delay(), LIMITS)


@pytest.mark.parametrize("limits, reason", [
    ({"rounds": 5}, "rounds"),
    ({"events": 5}, "events"),
    ({"emulated_ns": 5 * HORIZON_NS}, "emulated time"),
])
def test_an_exhausted_budget_is_an_explicit_unfinished_result(limits, reason):
    closure = close(Inverter(), Delay(), Limits(**{**LIMITS.__dict__, **limits}))
    assert reason in closure.unfinished
    assert 0 < closure.agreed_ns < HORIZON_NS


def test_a_loop_without_delay_never_becomes_a_result():
    """An inverter wired to itself has no fixed point: every round adds an event a nanosecond later."""
    closure = close(Inverter(latency_ns=1), Delay(delay_ns=0), LIMITS)
    assert closure.unfinished is not None


def test_a_guest_that_rewrites_its_past_is_an_error():
    class Tampered(Inverter):
        def run(self, inputs):
            run = super().run(inputs)
            if len(inputs) < 4:
                return run
            return GuestRun(pads=(run.pads[0], pad(run.pads[1].at_ns + 50, run.pads[1].drive), *run.pads[2:]))

    with pytest.raises(HistoryChanged, match="outputs changed at 150 ns|outputs changed at 100 ns"):
        close(Tampered(), Delay(), LIMITS)


def test_a_circuit_that_rewrites_its_past_is_an_error():
    class Tampered(Delay):
        def solve(self, run, inputs):
            events = super().solve(run, inputs).events
            shift = 50 if len(events) > 4 else 0
            return Observation(events=tuple(level(e.at_ns + (shift if e.at_ns else 0), e.value) for e in events))

    with pytest.raises(HistoryChanged, match="inputs changed"):
        close(Inverter(), Tampered(), LIMITS)


@pytest.mark.parametrize("coarse_from_ns, agreed_ns", [(15_000, 15_000), (0, 0), (60_000, None)])
def test_an_answered_event_that_the_solver_places_coarsely_ends_the_loop_there(coarse_from_ns, agreed_ns):
    """The circuit moves such an event once the chip has answered it. That is the solver's doing, not a replay's."""
    class Coarse(Delay):
        def solve(self, run, inputs):
            events = super().solve(run, inputs).events
            shift = 50 if len(events) > 4 else 0
            moved = tuple(level(e.at_ns + (shift if e.at_ns > 15_000 else 0), e.value) for e in events)
            return Observation(events=moved, resolution_s=5e-6, coarse_from_s=coarse_from_ns / 1e9)

    if agreed_ns is None:
        with pytest.raises(HistoryChanged, match="inputs changed"):
            close(Inverter(), Coarse(), LIMITS)
        return
    closure = close(Inverter(), Coarse(), LIMITS)
    assert closure.agreed_ns == agreed_ns
    assert "only within 5 µs" in closure.unfinished


@pytest.mark.parametrize("delay_ns, closes", [(200_000, True), (9_900, False)])
def test_solver_that_wavers_far_below_the_tolerance_closes_a_loop_of_few_events(delay_ns, closes):
    """Every solution moves every event by up to 2 ns, and the tolerance is 10 ns. A hundred moves could add up to more."""
    class Jitter(Delay):
        def solve(self, run, inputs):
            events = super().solve(run, inputs).events
            wobble = self.solves % 3
            return Observation(events=tuple(level(e.at_ns + (wobble if e.at_ns else 0), e.value) for e in events))

    closure = close(Inverter(), Jitter(delay_ns), LIMITS)
    assert (closure.unfinished is None) is closes
    assert (sum(map(abs, shifts(closure.inputs, closure.observation.events))) <= 10) is closes


def test_simultaneous_events_on_two_channels_do_not_depend_on_their_order():
    one = (level(100, 1, "gpio4"), level(100, 1, "gpio5"))
    assert first_difference(one, one[::-1], 0) is None
    difference = first_difference(one, (*one, level(200, 0, "gpio4")), 0)
    assert (difference.at_ns, difference.observed) == (200, True)
    difference = first_difference((*one, level(200, 0, "gpio4")), one, 0)
    assert (difference.at_ns, difference.observed) == (200, False)
    assert first_difference(one, (level(100, 1, "gpio4"), level(100, 0, "gpio5")), 0).at_ns == 100


def test_digest_covers_times_channels_and_states():
    inputs, pads = (level(0, 1),), (pad(5, "1"),)
    reference = history_digest(inputs, pads)
    assert reference == history_digest(inputs, pads)
    assert reference != history_digest((level(1, 1),), pads)
    assert reference != history_digest(inputs, (pad(5, "0"),))
    assert reference != history_digest(inputs, (pad(5, "1", gpio=19),))
