"""Verify a closed loop: repeat it, solve it finer, and settle otherwise whatever is not certain.

The nominal loop is closed several times from scratch and must repeat exactly. A fresh guest
run and a fresh solve then reproduce every exchanged event, and with the same outputs a finer
solver may move no event by more than the tolerance. After that the loop is closed again with a
finer solver from the start, and with the other valid outcomes of what is not certain. The checks
of each of these loops must also hold for outputs that are off by the error of their times.

The conclusion must hold in all of these, and none may raise a doubt that the nominal loop has
not. How far they move the events is only reported, because firmware can answer a nanosecond with
a millisecond. A result that fails any of this is inconclusive.
"""

from dataclasses import replace
from itertools import pairwise

from .chip import matched
from .corner import Comparison, Loops, Setup, digest, verdicts
from .history import NS, Observation, common_shifts, first_difference, shifts
from .locate import SolverFailure
from .loop import Closure, HistoryChanged
from .margins import Margins, finer_left_s, known_to_s, lone_changes, untold_s
from .outcomes import Outcomes
from .variants import NOMINAL, REFINED, listed

_ROUNDING = 1e-9


class Verification:
    """The nominal loop of one corner and everything that verifies it."""

    def __init__(self, setup: Setup, horizon_s: float):
        self.loops = Loops(setup, horizon_s)
        self._tolerance_s = setup.coupling["tolerance_s"]
        self.events: list[dict] = []
        self.estimates: dict[str, float | None] = {}

    @property
    def nominal(self) -> Closure:
        return self.loops.nominal.closure

    def verify(self) -> None:
        """Judge a finished nominal loop."""
        loops = self.loops
        for doubt in loops.doubts(self.nominal):
            loops.add(doubt.start_s, doubt.text)
        self._repeat()
        fresh = self._fresh()
        # The guest has now repeated itself exactly, so the other loops need not run a known history again.
        loops.guest.fresh = False
        finer = self._finer()
        (refined,) = loops.compare([REFINED])
        who = "a finer solver in its own closed loop"
        loops.judge([refined], who)
        if opened := {*refined.open_facts} - {*loops.nominal.open_facts}:
            loops.add(refined.from_s, f"{who} leaves {listed(opened)} open")
        for doubt in lone_changes(loops, refined):
            loops.add(doubt.start_s, doubt.text)
        self.estimates |= {"known_to_s": known_to_s(loops, refined), "untold_s": untold_s(self.nominal), "finer_left_s": finer_left_s(loops, refined)}
        Outcomes(loops, Margins(loops, refined, finer)).judge()
        self._exchanged(fresh, finer.observation if finer else None, refined)

    # The same loop again

    def _repeat(self) -> None:
        loops = self.loops
        for number in range(2, loops.coupling["repeats"] + 1):
            again = loops.close(loops.circuit_for(NOMINAL))
            if digest(again) != digest(self.nominal):
                raise HistoryChanged(f"repeat {number} of the same loop gave other event histories")
            loops.add_doubts(f"repeat {number}", loops.new_doubts(again))
            loops.repeats.append(replace(loops.nominal, variant=replace(NOMINAL, name=f"repeat {number}"), closure=again))

    def _fresh(self) -> Observation:
        """Run both sides once more, alone, on the final histories."""
        loops, nominal = self.loops, self.nominal
        run = loops.guest.run(nominal.inputs)
        if (run.pads, run.resets) != (nominal.run.pads, nominal.run.resets):
            raise HistoryChanged("a fresh guest run does not reproduce the outputs of the closed loop")
        fresh = loops.solve(loops.nominal.circuit, replace(nominal, run=run))
        if first_difference(nominal.inputs, fresh.observation.events, loops.limits.tolerance_ns):
            raise HistoryChanged("a fresh circuit solve does not reproduce the inputs of the closed loop")
        loops.add_doubts("a fresh run of both sides", loops.new_doubts(fresh))
        return fresh.observation

    # A finer solver

    def _finer(self) -> Closure | None:
        """What a finer solver sees if the outputs are the same, or nothing if it sees other events."""
        who, loops, nominal = "a finer solver with the same outputs", self.loops, self.nominal
        try:
            solved = loops.solve(loops.circuit_for(REFINED, loops.nominal.circuit), nominal)
        except SolverFailure as error:
            loops.add(0.0, f"{who} failed: {error}")
            return None
        loops.add_doubts(who, loops.new_doubts(solved))
        finer = solved.observation
        self._check_steps(finer)
        if shifts(nominal.inputs, finer.events, loops.limits.until_ns) is None:
            parting = first_difference(nominal.inputs, finer.events, loops.limits.tolerance_ns)
            loops.add(parting.at_ns / NS if parting else 0.0, f"{who} gives other events")
            return None
        if verdicts(solved) != verdicts(nominal):
            loops.add(0.0, f"{who} leads to another conclusion")
        return solved

    def _check_steps(self, finer: Observation) -> None:
        """Two samples in every pulse that matters. Between two samples even a finer solver sees nothing."""
        seen_s = 2 * max((later - earlier for earlier, later in pairwise(finer.times)), default=0.0)
        self.estimates |= {"shortest_seen_s": seen_s, "smallest_turn_v": finer.view.waves.error_v}
        shortest_s = self.loops.coupling["shortest_pulse_s"]
        if seen_s > shortest_s * (1 + _ROUNDING):
            self.loops.add(0.0, f"the solver's steps are too long to see every pulse of {shortest_s * 1e6:g} µs")

    def _exchanged(self, fresh: Observation, finer: Observation | None, refined: Comparison) -> None:
        """Every input event with its solver context and how far each finer solution moves it."""
        events = self.nominal.shown_inputs
        exchanges = matched(events, fresh.view)
        finer_times = [exchange.time_s for exchange in matched(events, finer.view)] if finer else [None] * len(events)
        loop_shifts = common_shifts(events, refined.closure.observation.events) if refined.finished else [None] * len(events)
        for event, exchange, finer_s, loop_ns in zip(events, exchanges, finer_times, loop_shifts, strict=True):
            row = {"at_ns": event.at_ns, "channel": event.channel, "value": event.value,
                   "earliest_s": exchange.earliest_s, "latest_s": exchange.latest_s}
            if exchange.crossing:
                row |= {"before_s": exchange.crossing.before_s, "after_s": exchange.crossing.after_s,
                        "interpolation_s": exchange.crossing.error_s}
            self.events.append({**row, "residual_s": event.at_ns / NS - exchange.time_s,
                                "refined_shift_s": None if finer_s is None else finer_s - exchange.time_s,
                                "loop_shift_s": None if loop_ns is None else loop_ns / NS})
        moved = next((row for row in self.events if abs(row["refined_shift_s"] or 0.0) > self._tolerance_s), None)
        if moved:
            self.loops.add(moved["at_ns"] / NS, "a finer solver with the same outputs moves an input event by "
                                                f"{abs(moved['refined_shift_s']) * 1e6:.3g} µs, more than the tolerance")
        unknown = {"refined_shift_s": finer is None, "loop_shift_s": not refined.finished}
        self.estimates |= {"tolerance_s": self._tolerance_s, "switching_s": self.nominal.observation.resolution_s} | {
            name: None if unknown.get(name) else max((abs(row.get(name) or 0.0) for row in self.events), default=0.0)
            for name in ("residual_s", "refined_shift_s", "loop_shift_s", "interpolation_s")}
