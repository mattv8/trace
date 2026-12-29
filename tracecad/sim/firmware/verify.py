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

import math
from collections import defaultdict
from dataclasses import replace

from .chip import matched
from .corner import Comparison, IncompleteObservation, Loops, Setup, digest, verdicts
from .enactment import unmatched_orders
from .history import NS, Doubt, Observation, common_shifts, first_difference, shifts
from .lineage import match_refined, match_variant
from .locate import SolverFailure
from .loop import Circuit, Closure, GuestFailure, HistoryChanged, follow_remaining
from .margins import (
    Margins,
    finer_left_s,
    largest_shown_s,
    lone_changes,
    untold_s,
)
from .outcomes import Outcomes
from .variants import NOMINAL, REFINED, Pair, Triple, listed

_ROUNDING = 1e-9
_MIN_RATIO = 1.5
_FOLLOWING = "a finer solver after following the remaining times"


def _configured_step(circuit: Circuit) -> float:
    step = getattr(circuit, "max_step_s", None)
    if type(step) not in (float, int) or not 0 < step < math.inf:
        raise SolverFailure("refinement needs a finite positive configured maximum step")
    return step


def _refinement(loops: Loops, fixed_step_s: float, refined: Comparison) -> dict[str, float]:
    nominal = _configured_step(loops.nominal.circuit)
    finer = _configured_step(refined.circuit)
    if fixed_step_s != finer:
        raise SolverFailure("refinement uses different maximum steps with fixed outputs and in its own loop")
    requested = loops.coupling["step_ratio"]
    achieved = nominal / finer
    if not _MIN_RATIO <= achieved < math.inf:
        raise SolverFailure(f"refinement needs a finite maximum-step ratio of at least {_MIN_RATIO}")
    return {"requested_ratio": requested, "nominal_max_step_s": nominal, "finer_max_step_s": finer,
            "achieved_ratio": achieved, "effective_ratio": min(requested, achieved)}


def _same_raw_changes(one: Closure, other: Closure, tolerance_s: float) -> bool:
    """Signed corrections need the same raw crossings, even while the chip was off."""
    before, after = one.observation.view.switches, other.observation.view.switches
    if before.keys() != after.keys():
        return False
    for channel, old in before.items():
        new = after[channel]
        if len(old) != len(new) or any(
            number != next_number or value != next_value or abs(time_s - next_s) > tolerance_s
            for (number, time_s, value), (next_number, next_s, next_value) in zip(old, new, strict=True)
        ):
            return False
    return True


class Verification:
    """The nominal loop of one corner and everything that verifies it."""

    def __init__(self, setup: Setup, horizon_s: float):
        self.loops = Loops(setup, horizon_s)
        self._tolerance_s = setup.coupling["tolerance_s"]
        self.events: list[dict] = []
        self.estimates: dict[str, float | None] = {}
        self.refinement: dict[str, float] | None = None
        self.coverage: dict | None = None

    @property
    def nominal(self) -> Closure:
        return self.loops.nominal.closure

    def verify(self) -> None:
        """Judge a finished nominal loop."""
        try:
            with self.loops.shared_pool():
                self._verify()
        except IncompleteObservation as error:
            # The nominal history is valid. Keep its checks and any already measured shifts, never the invalid solution.
            self.loops.add(0.0, str(error))
            self._withdraw_refinement()

    def _withdraw_refinement(self) -> None:
        self.refinement = None
        self.estimates.pop("known_to_s", None)
        self.estimates.pop("finer_left_s", None)

    def _verify(self) -> None:
        loops = self.loops
        for doubt in loops.doubts(self.nominal):
            loops.add(doubt.start_s, doubt.text)
        self._repeat()
        fresh = self._fresh()
        # The guest has now repeated itself exactly, so the other loops need not run a known history again.
        loops.guest.fresh = False
        requested = loops.coupling.get("step_ratio")
        if type(requested) not in (int, float) or not _MIN_RATIO <= requested <= 100:
            loops.add(0.0, "refinement needs a valid requested step ratio")
            self._exchanged(fresh, None, Comparison(REFINED))
            return
        finer, refined = None, Comparison(REFINED)
        try:
            finer, fixed_step_s = self._finer()
            (refined,) = loops.compare([REFINED])
            refined = self._judge_refinement(finer, fixed_step_s, refined)
        finally:
            self._exchanged(fresh, finer.observation if finer else None, refined)
        coverage = loops.coverage()
        if coverage is None:
            self._withdraw_refinement()
        elif not loops.reasons:
            self.coverage = coverage

    def _lone_doubts(self, refined: Comparison, ratio: float) -> bool:
        loops = self.loops
        known_s = (largest_shown_s(loops, refined, ratio) + finer_left_s(refined, ratio)
                   + self._tolerance_s + untold_s(self.nominal))
        doubts = list(lone_changes(loops, refined, known_s))
        for doubt in doubts:
            loops.add(doubt.start_s, doubt.text)
        return bool(doubts)

    def _follow_remaining(self, refined: Comparison, ratio: float) -> Comparison:
        loops = self.loops
        if not refined.finished or refined.problem or refined.found_facts - loops.nominal.found_facts:
            return refined
        best = refined
        while (prior := best.closure).left_ns:
            try:
                trial = follow_remaining(loops.guest, best.circuit, loops.limits, prior, loops.solve)
            except (GuestFailure, SolverFailure, HistoryChanged) as error:
                loops.add(0.0, f"{_FOLLOWING} failed: {error}")
                break
            if trial is None:
                break
            assumed = len(loops.assumed)
            found = loops._held(REFINED, (best.circuit, trial), lambda closure: loops._contradicts(REFINED, closure))
            loops.compared.pop()
            lone = self._lone_doubts(found, ratio)
            if found.problem:
                loops.judge([found], _FOLLOWING)
                break
            if opened := found.found_facts - best.found_facts:
                loops.add(found.from_s, f"{_FOLLOWING} leaves {listed(opened)} open")
                break
            if lone:
                break
            if trial.left_ns * 2 > prior.left_ns or not all(
                _same_raw_changes(old, trial, self._tolerance_s) for old in (prior, refined.closure)
            ):
                del loops.assumed[assumed:]
                break
            best = found
        loops.compared[-1] = best
        return best

    def _judge_refinement(self, finer: Closure | None, fixed_step_s: float | None, refined: Comparison) -> Comparison:
        loops = self.loops
        who = "a finer solver in its own closed loop"
        loops.judge([refined], who)
        nominal_facts = {*loops.nominal.open_facts}
        opened = {fact for fact in refined.open_facts if fact not in nominal_facts
                  and not (isinstance(fact, Pair | Triple) and self._covered_by_triple(fact))}
        if opened:
            loops.add(refined.from_s, f"{who} leaves {listed(opened)} open")
        if fixed_step_s is not None and refined.finished:
            try:
                self.refinement = _refinement(loops, fixed_step_s, refined)
            except SolverFailure as error:
                loops.add(0.0, str(error))
            else:
                ratio = self.refinement["effective_ratio"]
                if refined.closure.left_ns and not self._lone_doubts(refined, ratio):
                    refined = self._follow_remaining(refined, ratio)
                margins = Margins(loops, refined, finer, ratio)
                for doubt in lone_changes(loops, refined, margins.known_to_s):
                    loops.add(doubt.start_s, doubt.text)
                self.estimates |= {"known_to_s": margins.known_to_s, "untold_s": untold_s(self.nominal), "finer_left_s": margins.finer_left_s}
                outcomes = Outcomes(loops, margins)
                outcomes.judge()
                try:
                    self._additive_reading(refined, finer, margins, ratio, outcomes)
                except Exception as error:  # noqa: BLE001 - additive evidence must fail closed
                    loops.unmatched_events[:] = [Doubt(
                        0.0, "the events of the finer loop could not be matched to the nominal loop: "
                        f"{type(error).__name__}")]
        return refined

    def _covered_by_triple(self, fact: Pair | Triple) -> bool:
        """A refined group can narrow to fewer joint orders, or to two of the three crossings."""
        for old in self.loops.nominal.found_facts:
            if not isinstance(old, Triple):
                continue
            if isinstance(fact, Triple):
                if old.changes == fact.changes and set(fact.outcomes) <= set(old.outcomes):
                    return True
            elif fact.one in old.changes and fact.two in old.changes:
                a, b = old.changes.index(fact.one), old.changes.index(fact.two)
                strict = {order.ticks[a] < order.ticks[b] for order in old.outcomes if order.ticks[a] != order.ticks[b]}
                if len(strict) == 2:
                    return True
        return False

    def _check_triple_findings(self, observation: Observation, who: str) -> None:
        for fact in observation.view.uncertain:
            if isinstance(fact, Triple) and not self._covered_by_triple(fact):
                self.loops.add(fact.at_s, f"{who} leaves {fact} open")

    def _additive_reading(self, refined, finer, margins, ratio, outcomes) -> None:
        loops = self.loops
        if loops.reasons:
            return
        loops.unmatched_events.extend(unmatched_orders(
            list(outcomes._tree.values()), outcomes._settles, loops.coupling["tolerance_s"]))
        matching = match_refined(self.nominal, finer, refined.closure, margins.corrected,
                                          tolerance_s=self._tolerance_s, ratio=ratio,
                                          end_ns=loops.limits.horizon_ns + margins.known_to_s * NS,
                                          supply=loops.coupling["supply"], spell_evidence=margins.spell_evidence)
        self._unmatched_lone(refined, margins, matching)
        margins.unmatched_distances(matching.unconfirmed_events)
        for start in sorted(matching.unconfirmed_spells & margins._spells_s.keys()):
            loops.unmatched_events.append(Doubt(start / NS, f"the low-voltage period that begins at {start / NS:.9g} s "
                                                          "has no counterpart in the finer loop"))
        margins.unattributed_pads(matching, lambda item: match_variant(
            loops.nominal, item, end_ns=loops.limits.horizon_ns + margins.known_to_s * NS))

    def _unmatched_lone(self, refined, margins, matching) -> None:
        nominal, finer = self.nominal, refined.closure
        for old, new, is_pad in ((nominal.inputs, finer.inputs, False), (nominal.run.pads, finer.run.pads, True)):
            tracks = defaultdict(list)
            for event in new:
                tracks[event.track].append(event)
            positions = defaultdict(int)
            for event, shift in zip(old, common_shifts(old, new), strict=True):
                index = positions[event.track]
                positions[event.track] += 1
                if shift is None:
                    continue
                other = tracks[event.track][index]
                if is_pad and event.at_ns == other.at_ns == 0:
                    continue
                flagged = ((event.gpio, event.at_ns) in matching.unconfirmed_pads) if is_pad else event in matching.unconfirmed_events
                if flagged and any(candidate.at_ns - margins.known_to_s * NS <= self.loops.limits.horizon_ns
                                   for candidate in (event, other)):
                    name = f"gpio{event.gpio}" if is_pad else event.channel
                    self.loops.unmatched_events.append(Doubt(
                        min(event.at_ns, self.loops.limits.horizon_ns) / NS,
                        f"the change of {name} at {event.at_ns / NS:.9g} s in the nominal loop is not shown "
                        f"to be the one at {other.at_ns / NS:.9g} s in the finer loop, "
                        "so nobody can say whether the run has this change"))

    # The same loop again

    def _repeat(self) -> None:
        loops = self.loops
        for number in range(2, loops.coupling["repeats"] + 1):
            again = loops.close(loops.circuit_for(NOMINAL))
            if digest(again) != digest(self.nominal):
                raise HistoryChanged(f"repeat {number} of the same loop gave other event histories")
            loops.add_doubts(f"repeat {number}", loops.new_doubts(again))
            self._check_triple_findings(again.observation, f"repeat {number}")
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
        self._check_triple_findings(fresh.observation, "a fresh run of both sides")
        return fresh.observation

    # A finer solver

    def _finer(self) -> tuple[Closure | None, float | None]:
        """The fixed-output comparison and the maximum step of the circuit that ran it."""
        who, loops, nominal = "a finer solver with the same outputs", self.loops, self.nominal
        try:
            circuit = loops.circuit_for(REFINED, loops.nominal.circuit)
            solved = loops.solve(circuit, nominal)
        except SolverFailure as error:
            loops.add(0.0, f"{who} failed: {error}")
            return None, None
        loops.add_doubts(who, loops.new_doubts(solved))
        finer = solved.observation
        self._check_triple_findings(finer, who)
        self._check_steps(finer, circuit.largest_gap_s)
        try:
            step_s = _configured_step(circuit)
        except SolverFailure as error:
            # The shifts were measured even when the adapter cannot substantiate its configured step.
            loops.add(0.0, f"{who} failed: {error}")
            step_s = None
        if shifts(nominal.inputs, finer.events, loops.limits.until_ns) is None:
            parting = first_difference(nominal.inputs, finer.events, loops.limits.tolerance_ns)
            loops.add(parting.at_ns / NS if parting else 0.0, f"{who} gives other events")
            return None, step_s
        if verdicts(solved) != verdicts(nominal):
            loops.add(0.0, f"{who} leads to another conclusion")
        return solved, step_s

    def _check_steps(self, finer: Observation, largest_gap_s: float) -> None:
        """Two samples in every pulse that matters. Between two samples even a finer solver sees nothing."""
        seen_s = 2 * largest_gap_s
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
