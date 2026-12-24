"""Couple an emulated chip and a declared bench, and state how far each result can be trusted.

The nominal loop is closed several times from scratch and must repeat exactly. A fresh
guest run and a fresh solve then reproduce every exchanged event. With the same outputs a
finer solver may move no event by more than the tolerance, and the solver has to place
abrupt events that closely too. More loops change what is not certain: a finer solver from
the start, undefined input levels read as early and as late as a valid chip may read them,
and accepted unknown drives at both levels. The conclusion must hold in all of them. How
far they move the events is reported, because firmware can answer a nanosecond with a
millisecond. A result that depends on any of this is inconclusive, never a pass.
"""

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from itertools import groupby
from typing import Literal

from .chip import ChipView, Exchange, undeclared_states
from .circuit import BenchCircuit, select
from .coupling_contracts import Coupling, Reading
from .history import (
    NS,
    Assumed,
    Event,
    GuestRun,
    InputEvent,
    Observation,
    first_difference,
    history_digest,
    shifts,
)
from .locate import SolverFailure
from .loop import (
    Circuit,
    Closure,
    Guest,
    GuestFailure,
    HistoryChanged,
    Limits,
    close,
)

SCHEMA = "trace.coupling/1"
LIMITATIONS = (
    "Emulated firmware against a simulated circuit. It is not a hardware measurement and qualifies nothing.",
    "Instruction timing is the emulator's fixed rate, not the chip's. Only peripheral timing follows the chip's clocks.",
    "Pads have no clamp diodes: a pin driven above its supply does not feed the chip.",
)


@dataclass(frozen=True)
class Variant:
    """How one loop reads undefined inputs, what it takes for an unknown drive, and how fine its solver is."""

    name: str
    reading: Reading = "declared"
    assume: Assumed = "Z"
    refined: bool = False


NOMINAL = Variant("declared")
REFINED = Variant("refined", refined=True)
CircuitFor = Callable[[Variant], Circuit]


@dataclass(frozen=True)
class _Unknown:
    """A time for which the emulator cannot state what a pad does, or whether a released pad is pulled."""

    gpio: int
    what: Literal["drive", "pull"]
    start_s: float
    end_s: float
    accepted: bool

    def __str__(self) -> str:
        return f"GPIO{self.gpio} has an unknown {self.what} for {(self.end_s - self.start_s) * 1e6:.3g} µs"


@dataclass
class _Comparison:
    """A verifying loop against the nominal one. It has no closure if one of the two sides failed."""

    variant: Variant
    failure: str | None = None
    closure: Closure | None = None
    same_checks: bool = False
    input_shifts: list[int] | None = None
    pad_shifts: list[int] | None = None

    @property
    def finished(self) -> bool:
        return self.closure is not None and self.closure.unfinished is None

    @property
    def same_events(self) -> bool:
        return self.finished and self.input_shifts is not None and self.pad_shifts is not None

    @property
    def problem(self) -> str | None:
        """Why the loop does not confirm the conclusion: the checks, or without any checks the order of the events."""
        if self.closure is None:
            return f"failed: {self.failure}"
        if self.closure.unfinished:
            return f"did not finish: {self.closure.unfinished}"
        same = self.same_checks if _checks(self.closure) else self.same_events
        return None if same else "leads to another conclusion"

    @property
    def largest_shift_s(self) -> float | None:
        if not self.same_events:
            return None
        return max(map(abs, (*self.input_shifts, *self.pad_shifts)), default=0) / NS


@dataclass
class _Findings:
    """Reasons why a result does not hold, each with the time from which it matters."""

    reasons: list[dict] = field(default_factory=list)

    def add(self, time_s: float, text: str) -> None:
        self.reasons.append({"time_s": time_s, "text": text})


def limits(coupling: dict, horizon_s: float) -> Limits:
    """The declared budget of one closed loop."""
    budget = coupling["budget"]
    return Limits(horizon_ns=round(horizon_s * NS), tolerance_ns=coupling["tolerance_s"] * NS, rounds=budget["rounds"],
                  events=budget["events"], emulated_ns=round(budget["emulated_s"] * NS))


def _checks(closure: Closure) -> list[dict]:
    return closure.observation.solution.checks()


def _digest(closure: Closure) -> str:
    return history_digest(closure.inputs, closure.run.pads, closure.run.resets)


def _matched(inputs: Sequence[InputEvent], view: ChipView) -> list[Exchange]:
    """The exchange behind every input event, in the order of the events."""
    waiting = {}
    for exchange in view.exchanges:
        waiting.setdefault(exchange.event.track, []).append(exchange)
    return [waiting[event.track].pop(0) for event in inputs]


def _largest(values: Iterable[float | None]) -> float:
    return max((abs(value) for value in values if value is not None), default=0.0)


class _CountedGuest:
    """Counts the runs of a guest, and answers a history it has already run from memory unless told to run it again."""

    def __init__(self, guest: Guest):
        self._guest, self._known = guest, {}
        self.idle = guest.idle
        self.runs = 0
        self.fresh = True

    def run(self, inputs: tuple[InputEvent, ...]) -> GuestRun:
        if self.fresh or inputs not in self._known:
            self.runs += 1
            self._known[inputs] = self._guest.run(inputs)
        return self._known[inputs]


class _CornerRun:
    """The nominal loop of one corner and every loop that verifies it."""

    def __init__(self, setup: "Setup", horizon_s: float):
        self._coupling, self._guest, self._circuit_for = setup.coupling, _CountedGuest(setup.guest), setup.circuit_for
        self._tolerance_s = self._coupling["tolerance_s"]
        self._limits = limits(self._coupling, horizon_s)
        self._loops = self._solves = 0
        self._found = _Findings()

    def report(self) -> dict:
        circuit = self._circuit_for(NOMINAL)
        nominal = self._close(circuit)
        summary = self._summary(nominal)
        if nominal.unfinished:
            return {**summary, "status": "unfinished", "agreed_until_s": nominal.agreed_ns / NS,
                    "reasons": [{"time_s": nominal.agreed_ns / NS, "text": nominal.unfinished}], "checks": []}
        self._repeat(nominal)
        verified = self._verify(nominal, circuit)
        # The guest has now repeated itself exactly, so the other loops need not run a known history again.
        self._guest.fresh = False
        unknowns = self._unknown_states(nominal.run)
        compared = {variant.name: self._compare(variant, nominal, circuit) for variant in self._variants(unknowns)}
        rows, bounds = self._bounds(nominal, verified, self._finer_times(nominal, circuit), compared[REFINED.name])
        self._judge_loops(nominal, compared)
        self._judge_doubts(nominal, compared)
        self._judge_unknowns(unknowns, compared)
        reasons = sorted(self._found.reasons, key=lambda reason: reason["time_s"])
        checks = _checks(nominal)
        if reasons:
            checks = [{**check, "status": "unknown"} if check["status"] == "pass" else check for check in checks]
        return {
            **self._summary(nominal), "status": "inconclusive" if reasons else "closed", "reasons": reasons,
            **({"inconclusive_from_s": reasons[0]["time_s"]} if reasons else {}),
            "inputs": rows, "bounds": bounds, "checks": checks, "repeats": self._coupling["repeats"],
            "unknown_states": [{"gpio": item.gpio, "what": item.what, "start_s": item.start_s, "end_s": item.end_s,
                                "verified": item.accepted and self._harmless(compared)} for item in unknowns],
            "variants": [{"name": name, "finished": item.finished, "same_events": item.same_events,
                          "same_checks": item.same_checks, "largest_shift_s": item.largest_shift_s}
                         for name, item in compared.items()],
        }

    # Loops

    def _close(self, circuit: Circuit, start: Closure | None = None) -> Closure:
        closure = close(self._guest, circuit, self._limits, start)
        self._loops += 1
        self._solves += closure.rounds
        return closure

    def _repeat(self, nominal: Closure) -> None:
        for number in range(2, self._coupling["repeats"] + 1):
            if _digest(self._close(self._circuit_for(NOMINAL))) != _digest(nominal):
                raise HistoryChanged(f"repeat {number} of the same loop gave other event histories")

    def _variants(self, unknowns: Sequence[_Unknown]) -> list[Variant]:
        found = [REFINED, *(Variant(name, reading=name) for name in self._coupling["readings"][1:])]
        if unknowns:
            found += [Variant("unknown-low", assume="0"), Variant("unknown-high", assume="1")]
        return found

    def _compare(self, variant: Variant, nominal: Closure, circuit: Circuit) -> _Comparison:
        try:
            if variant.refined:
                # The finer solver has to show how its small differences add up along the whole loop.
                closure = self._close(self._circuit_for(variant))
            else:
                closure = self._close(self._follower(variant, circuit), nominal)
        except (SolverFailure, GuestFailure, HistoryChanged) as error:
            return _Comparison(variant, str(error))
        same_checks = [item["status"] for item in _checks(closure)] == [item["status"] for item in _checks(nominal)]
        return _Comparison(variant, None, closure, same_checks, shifts(nominal.inputs, closure.observation.events),
                           shifts(nominal.run.pads, closure.run.pads))

    def _follower(self, variant: Variant, circuit: Circuit) -> Circuit:
        follower = self._circuit_for(variant)
        follower.follow(circuit)
        return follower

    # Verification

    def _verify(self, nominal: Closure, circuit: Circuit) -> ChipView:
        """Run both sides once more, alone, on the final histories."""
        run = self._guest.run(nominal.inputs)
        for old, new in ((nominal.run.pads, run.pads), (nominal.run.resets, run.resets)):
            if first_difference(old, new, self._limits.tolerance_ns):
                raise HistoryChanged("a fresh guest run does not reproduce the outputs of the closed loop")
        view = self._solve(circuit, run, nominal.inputs)
        if first_difference(nominal.inputs, view.events, self._limits.tolerance_ns):
            raise HistoryChanged("a fresh circuit solve does not reproduce the inputs of the closed loop")
        return view

    def _finer_times(self, nominal: Closure, circuit: Circuit) -> list[float | None]:
        """When a finer solver sees each event if the outputs are the same, or nothing if it sees other events."""
        events = nominal.inputs
        same_outputs = "a finer solver with the same outputs"
        try:
            finer = self._solve(self._follower(REFINED, circuit), nominal.run, events)
        except SolverFailure as error:
            self._found.add(0.0, f"{same_outputs} failed: {error}")
            return [None] * len(events)
        if shifts(events, finer.events) is None:
            parting = first_difference(events, finer.events, self._limits.tolerance_ns)
            self._found.add(parting.at_ns / NS if parting else 0.0, f"{same_outputs} gives other events")
            return [None] * len(events)
        return [exchange.time_s for exchange in _matched(events, finer)]

    def _solve(self, circuit: Circuit, run: GuestRun, inputs: tuple[InputEvent, ...]) -> ChipView:
        self._solves += 1
        return circuit.solve(run, inputs).view

    def _bounds(self, nominal: Closure, verified: ChipView, finer_times: Sequence[float | None],
                refined: _Comparison) -> tuple[list[dict], dict]:
        events = nominal.inputs
        exchanges = _matched(events, verified)
        loop_shifts = refined.input_shifts if refined.same_events else [None] * len(events)
        rows = []
        for event, exchange, finer_s, loop_ns in zip(events, exchanges, finer_times, loop_shifts, strict=True):
            row = {"at_ns": event.at_ns, "channel": event.channel, "value": event.value,
                   "earliest_s": exchange.earliest_s, "latest_s": exchange.latest_s}
            if exchange.crossing:
                row |= {"before_s": exchange.crossing.before_s, "after_s": exchange.crossing.after_s,
                        "interpolation_s": exchange.crossing.error_s}
            rows.append({**row, "residual_s": event.at_ns / NS - exchange.time_s,
                         "refined_shift_s": None if finer_s is None else finer_s - exchange.time_s,
                         "loop_shift_s": None if loop_ns is None else loop_ns / NS})
        self._judge_solver(nominal.observation, rows)
        return rows, {"tolerance_s": self._tolerance_s, "switching_s": nominal.observation.resolution_s} | {
            name: _largest(row.get(name) for row in rows)
            for name in ("residual_s", "refined_shift_s", "loop_shift_s", "interpolation_s")}

    def _judge_solver(self, observation: Observation, rows: Sequence[dict]) -> None:
        if observation.coarse_from_s < math.inf:
            self._found.add(observation.coarse_from_s, "the solver places an abrupt event of the circuit only within "
                                                       f"{observation.resolution_s * 1e6:.3g} µs, more than the tolerance")
        moved = next((row for row in rows if abs(row["refined_shift_s"] or 0.0) > self._tolerance_s), None)
        if moved:
            self._found.add(moved["at_ns"] / NS, "a finer solver with the same outputs moves an input event by "
                                                 f"{abs(moved['refined_shift_s']) * 1e6:.3g} µs, more than the tolerance")

    # Judgement

    def _judge_loops(self, nominal: Closure, compared: dict[str, _Comparison]) -> None:
        """A conclusion must hold with a finer solver and for every valid input threshold."""
        for name in (REFINED.name, *self._coupling["readings"][1:]):
            problem = compared[name].problem
            if problem:
                loop = "a finer solver in its own closed loop" if name == REFINED.name else (
                    f"the {name} reading of undefined input levels")
                self._found.add(self._parting_s(nominal, compared[name]), f"{loop} {problem}")

    def _judge_doubts(self, nominal: Closure, compared: dict[str, _Comparison]) -> None:
        settled = all(name in compared and not compared[name].problem for name in ("early", "late"))
        for doubt in nominal.observation.view.doubts:
            if not (doubt.covered and settled):
                self._found.add(doubt.start_s, doubt.text)
        for doubt in (*nominal.run.doubts, *undeclared_states(self._coupling["pins"], nominal.run)):
            self._found.add(doubt.start_s, doubt.text)

    def _parting_s(self, nominal: Closure, item: _Comparison) -> float:
        if item.closure is None:
            return 0.0
        difference = first_difference(nominal.inputs, item.closure.inputs, self._limits.tolerance_ns)
        return difference.at_ns / NS if difference else 0.0

    def _unknown_states(self, run: GuestRun) -> list[_Unknown]:
        """Every time a declared state is not certain. Only an unknown drive needs an accepted length."""
        found = []
        for pin in self._coupling["pins"]:
            changes = [change for change in run.pads if change.gpio == pin["gpio"]]
            ends = [change.at_ns for change in changes[1:]] + [self._limits.horizon_ns] * bool(changes)
            for what, group in groupby(zip(changes, ends, strict=True), key=lambda item: item[0].unknown):
                spell = list(group)
                start_s, end_s = spell[0][0].at_ns / NS, spell[-1][1] / NS
                if what == "drive" and "output" in pin:
                    longest_s = pin.get("unknown", {}).get("longest_s", 0.0)
                    found.append(_Unknown(pin["gpio"], what, start_s, end_s, end_s - start_s <= longest_s))
                elif what == "pull" and "pull_ohm" in pin:
                    found.append(_Unknown(pin["gpio"], what, start_s, end_s, True))
        return found

    @staticmethod
    def _harmless(compared: dict[str, _Comparison]) -> bool:
        both = [compared.get(name) for name in ("unknown-low", "unknown-high")]
        return all(item and not item.problem for item in both)

    def _judge_unknowns(self, unknowns: Sequence[_Unknown], compared: dict[str, _Comparison]) -> None:
        for item in unknowns:
            if not item.accepted:
                self._found.add(item.start_s, f"{item}, longer than the declaration accepts")
            elif not self._harmless(compared):
                self._found.add(item.start_s, f"{item}, and the result depends on the level it is given")

    # Report

    def _summary(self, closure: Closure) -> dict:
        solution, view = closure.observation.solution, closure.observation.view
        return {
            "events_sha256": _digest(closure),
            "inputs": [_row(event, channel=event.channel, value=event.value) for event in closure.inputs],
            "outputs": [_row(change, gpio=change.gpio, drive=change.drive, pull=change.pull)
                        for change in closure.run.pads],
            "resets": [_row(reset, origin=reset.origin, cause=reset.cause, scope=reset.scope)
                       for reset in closure.run.resets],
            "chip_on": [{"start_s": start, "end_s": end} for start, end in view.on],
            "outside_range": [{"start_s": item.start_s, "end_s": item.end_s, "extreme_v": item.extreme_v}
                              for item in view.outside],
            "compiled_sha256": solution.compiled_sha256, "waveform_sha256": solution.waveform_sha256,
            "guest": closure.run.evidence,
            "effort": {"loops": self._loops, "solver_runs": self._solves, "guest_runs": self._guest.runs,
                       "emulated_s": self._guest.runs * self._limits.horizon_ns / NS},
        }


def _row(event: Event, **state) -> dict:
    return {"at_ns": event.at_ns, **state}


_WORST_FIRST = ("failed", "unfinished", "inconclusive", "closed")


@dataclass(frozen=True)
class Setup:
    """What the loops of one corner need."""

    coupling: dict
    guest: Guest
    circuit_for: CircuitFor


def couple_corners(setups: dict[str, Setup], horizon_s: float) -> dict:
    """Close and verify the loop at every corner, each on its own. A corner that fails does not hide the others."""
    corners = []
    for corner, setup in setups.items():
        try:
            report = _CornerRun(setup, horizon_s).report()
        except ValueError as error:
            report = {"status": "failed", "reasons": [{"time_s": 0.0, "text": str(error)}], "checks": []}
        corners.append({"corner": corner, **report})
    coupling = next(iter(setups.values())).coupling
    return {
        "schema": SCHEMA, "coupling": coupling["id"], "bench": coupling["bench"], "ref": coupling["ref"],
        "target": coupling["target"], "horizon_s": horizon_s, "qualifying": False,
        "status": min((corner["status"] for corner in corners), key=_WORST_FIRST.index),
        "corners": corners, "limitations": list(LIMITATIONS),
    }


def corner_names(design: dict, coupling: dict) -> list[str]:
    bench = next((item for item in design["simulation_spec"]["testbenches"] if item["id"] == coupling["bench"]), {})
    return [corner["id"] for corner in bench.get("corners") or [{"id": "nominal"}]]


def couple(design: dict, guest: Guest, *, coupling_id: str | None = None, corners: Sequence[str] | None = None) -> dict:
    """Run one declared coupling of a design at the named corners of its bench, or at all of them."""
    coupling = Coupling.model_validate(select(design, coupling_id)).model_dump(exclude_none=True)
    names = corners or corner_names(design, coupling)
    horizons = {BenchCircuit(design, coupling, name).horizon_s for name in names}

    def circuit_for(corner: str) -> CircuitFor:
        return lambda variant: BenchCircuit(design, coupling, corner, reading=variant.reading, assume=variant.assume,
                                            refined=variant.refined)

    return couple_corners({name: Setup(coupling, guest, circuit_for(name)) for name in names}, horizons.pop())


if __name__ == "__main__":
    from .command import main

    raise SystemExit(main())
