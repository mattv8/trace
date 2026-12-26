"""Solve a declared transient bench with the pads and the supply current of an emulated chip."""

import math
from bisect import bisect_left
from collections.abc import Iterable, Iterator, Sequence
from copy import deepcopy
from dataclasses import replace
from itertools import accumulate, pairwise

from pydantic import ValidationError

from .. import service
from ..compiler import refinement_baseline
from ..compiler.stimuli import requested_reltol
from ..contracts import FINEST_RELTOL, MAX_SAMPLES, excess
from .chip import ChipBoundary, Waveforms, value_at
from .coupling_contracts import MAX_HORIZON_S
from .history import (
    GuestRun,
    InputEvent,
    Observation,
    Rounds,
    gpio_channel,
    loop_ends_s,
)
from .locate import Locator, SolverFailure
from .variants import NOMINAL, Variant

_SUPPLY, _ENABLE = "chip-supply", "chip-enable"
_USUAL_VNTOL = 1e-6
_ROUNDING_S = 1e-12  # Two solver samples are never closer.
_SMALLEST_REFINEMENT = 1.5
MOST_PAD_STATES = 4096  # Of the bench contract.
_MOST_PULSES = MAX_SAMPLES // 4  # Each has four corners, and the solver takes a sample at every one of them.
_CLEARANCE = 2  # A pad's states have to be further apart than its edge.
# Share of the sample budget for the steps of a finer solution. Edges and stops need the rest.
_REFINED_SHARE = 0.6
# Closed-loop verification runs many bounded solves; a verdict must not depend on machine load.
_LONGEST_SOLVE_S = 120


def select(design: dict, coupling_id: str | None = None) -> dict:
    """The named coupling of a design, or its first one."""
    couplings = (design.get("simulation_spec") or {}).get("couplings") or []
    found = next((item for item in couplings if coupling_id in (None, item["id"])), None)
    if found is None:
        raise ValueError("NO_COUPLING: the design declares no such coupling")
    return found


def _with_stops(pad: dict, stops: Sequence[float]) -> dict:
    """Repeat the pad's state at every stop, clear of its own edges and of the stops before."""
    states, clearance = [*pad["states"]], _CLEARANCE * pad["edge_s"]
    times = [state["time_s"] for state in states]
    for stop in stops:
        index = bisect_left(times, stop)
        if all(abs(time - stop) > clearance for time in times[max(index - 1, 0):index + 1]):
            times.insert(index, stop)
            states.insert(index, {"time_s": stop, "level": states[index - 1]["level"]})
    return {**pad, "states": states}


def _edges(stimulus: dict, duration_s: float, step_s: float) -> Iterator[float]:
    """The corners of a declared source or load current, and of its series contact."""
    yield from (point[0] for point in stimulus.get("points") or [])
    contact = stimulus.get("contact")
    if contact:
        yield from (edge + offset for interval in contact["closed_s"] for edge in interval
                    for offset in (0.0, contact["transition_s"]))
    if stimulus["kind"] == "pulse":
        # The solver gives an edge without a declared duration its own step.
        corners = list(accumulate((stimulus.get("delay_s") or 0.0, stimulus.get("rise_s") or step_s, stimulus["width_s"],
                                   stimulus.get("fall_s") or step_s)))
        for number in range(math.ceil(duration_s / stimulus["period_s"])):
            yield from (corner + number * stimulus["period_s"] for corner in corners)


def until(end_s: float, times: Sequence[float], columns: Iterable[Sequence[float]]) -> tuple[list[float], list[list[float]]]:
    """The samples of a run that ends at end_s. The solver has stopped there, or within an edge of a pad."""
    kept = bisect_left(times, end_s - _ROUNDING_S)
    return [*times[:kept], end_s], [[*values[:kept], value_at(times, values, end_s)] for values in columns]


def error_v(reltol: float, vntol: float, supply: Sequence[float]) -> float:
    """What a solver with these tolerances can make of a voltage up to the supply, in either direction."""
    return 2 * (reltol * max(map(abs, supply)) + vntol)


def pad_corners(pad: dict) -> Iterator[float]:
    """Both ends of every edge of a pad."""
    for earlier, later in pairwise(pad["states"]):
        yield later["time_s"]
        if later["level"] != earlier["level"]:
            yield later["time_s"] + pad["edge_s"]


def _scheduled(bench: dict, step_s: float) -> list[float]:
    """Where the solver stops by itself, because an edge is declared there."""
    stimuli = [*bench.get("sources", []), *(load["current"] for load in bench.get("loads", []) if load.get("current"))]
    # Counted before anything is rounded: a period can be so short that no integer holds the number of its pulses.
    pulses = sum(bench["duration_s"] / stimulus["period_s"] for stimulus in stimuli if stimulus["kind"] == "pulse")
    if pulses > _MOST_PULSES:
        raise ValueError(f"PULSES: the bench has {pulses:.3g} pulses in its run, and a coupled one can have {_MOST_PULSES}")
    edges = [edge for stimulus in stimuli for edge in _edges(stimulus, bench["duration_s"], step_s)]
    return edges + [corner for pad in bench.get("pads", []) for corner in pad_corners(pad)]


class BenchCircuit:
    """One corner of the bench a coupling names, for one closed loop. Every call solves the bench from time zero."""

    def __init__(self, design: dict, coupling: dict, corner: str, variant: Variant = NOMINAL):
        self._coupling, self._corner, self._variant = coupling, corner, variant
        self._spec = {key: value for key, value in design["simulation_spec"].items() if key != "couplings"}
        if self._spec.get("firmware"):
            raise ValueError("REPLAY: a recorded firmware cannot drive the bench of an emulated chip")
        self._design = design
        self._bench, self._voltage_reltol = self._prepared()
        self._refined_reltol: float | None = None
        self.horizon_s = self._bench["duration_s"]
        self._bench["duration_s"] = loop_ends_s(coupling["tolerance_s"], self.horizon_s)
        if too_much := excess(self._bench):
            raise ValueError(too_much)
        self._largest_step_s = (self._bench.get("solver") or {}).get("max_step_s", self._bench["step_s"])
        tolerance_s = coupling["tolerance_s"] / (coupling["step_ratio"] if variant.refined else 1)
        self._locator = Locator(self._largest_step_s, tolerance_s, _CLEARANCE * coupling["edge_s"])
        self._rounds = Rounds()
        self._pads = self._connections()
        chip_corner = (coupling.get("corners") or {}).get(corner)
        self._boundary = ChipBoundary(coupling, self.horizon_s, variant, chip_corner)

    @property
    def max_step_s(self) -> float:
        return self._largest_step_s

    def _prepared(self) -> tuple[dict, float]:
        bench = next((item for item in self._spec["testbenches"] if item["id"] == self._coupling["bench"]), None)
        if bench is None or bench["analysis"] != "tran":
            raise ValueError("UNKNOWN_BENCH: a coupling needs a declared transient bench")
        if bench["duration_s"] > MAX_HORIZON_S:
            raise ValueError(f"HORIZON: a coupled bench lasts at most {MAX_HORIZON_S:g} s")
        if (bench.get("solver") or {}).get("record_from_s"):
            raise ValueError("RECORDING: a coupled bench is recorded from time zero")
        if self._corner not in [corner["id"] for corner in bench.get("corners") or [{"id": "nominal"}]]:
            raise ValueError("UNKNOWN_CORNER: select a declared corner")
        bench = deepcopy(bench)
        voltage_reltol = requested_reltol(bench)
        if self._variant.refined:
            bench["solver"] = self._finer_step(bench)
            # A device's solver setting must not shrink the room a firmware input or supply needs at a level.
            voltage_reltol = max(voltage_reltol / self._coupling["reltol_ratio"], FINEST_RELTOL)
        return bench, voltage_reltol

    def _finer_step(self, bench: dict) -> dict:
        solver = {key: value for key, value in (bench.get("solver") or {}).items() if value is not None}
        largest = solver.get("max_step_s", bench["step_s"])
        solver["max_step_s"] = max(largest / self._coupling["step_ratio"],
                                   bench["duration_s"] / (_REFINED_SHARE * MAX_SAMPLES))
        if largest / solver["max_step_s"] < _SMALLEST_REFINEMENT:
            raise SolverFailure("REFINEMENT: the sample budget leaves no room for a finer solver step")
        return solver

    def _finer_reltol(self, bench: dict) -> float:
        try:
            case = service.prepare(self._design_with_bench(bench), {"bench": bench["id"], "corner": self._corner})
            reltol = refinement_baseline(case.design, case.bench, case.corner)
        except ValueError as error:
            raise SolverFailure(str(error)) from error
        return max(reltol / self._coupling["reltol_ratio"], FINEST_RELTOL)

    def _connections(self) -> dict[str, dict]:
        """Net and pad of every declared chip pin, by its pad name."""
        ref = self._coupling["ref"]
        component = next((item for item in self._design["components"] if item["ref"] == ref), None)
        if component is None:
            raise ValueError(f"UNKNOWN_CHIP: {ref} is not in the design")
        supply, enable = self._coupling["supply"], self._coupling.get("enable")
        pads = [supply["pad"], *(pin["pad"] for pin in self._coupling["pins"])]
        pads += [enable["pad"]] if enable else []
        pads += [supply["ground_pad"]] if "ground_pad" in supply else []
        missing = [pad for pad in pads if not component["pins"].get(pad)]
        if missing:
            raise ValueError(f"UNCONNECTED: pad {missing[0]} of {ref} has no net")
        ground = component["pins"][supply["ground_pad"]] if "ground_pad" in supply else self._spec["ground"]
        self._returns = {} if ground == self._spec["ground"] else {"return_net": ground}
        if "ground_pad" in supply:
            self._returns["return_at"] = {"ref": ref, "pad": supply["ground_pad"]}
        return {pad: {"net": component["pins"][pad], "at": {"ref": ref, "pad": pad}} for pad in pads}

    def _probes(self) -> list[dict]:
        watched = {_SUPPLY: self._coupling["supply"]["pad"]}
        if "enable" in self._coupling:
            watched[_ENABLE] = self._coupling["enable"]["pad"]
        watched |= {f"chip-{gpio_channel(pin['gpio'])}": pin["pad"] for pin in self._coupling["pins"] if "input" in pin}
        return [{"id": name, "kind": "voltage", **self._pads[pad], **self._returns} for name, pad in watched.items()]

    def _drivers(self, run: GuestRun) -> list[dict]:
        supply = self._pads[self._coupling["supply"]["pad"]]
        # The rails of a pin are those of the chip, behind any copper between its pads and the rest of their nets.
        rails = {**self._returns, "supply_net": supply["net"], "supply_at": supply["at"]}
        nets = {str(pin["gpio"]): {**self._pads[pin["pad"]], **rails} for pin in self._coupling["pins"]}
        return self._boundary.drivers(run, nets)

    def _driven_bench(self, drivers: list[dict], inputs: tuple[InputEvent, ...]) -> dict:
        supply = self._pads[self._coupling["supply"]["pad"]]
        bench = {**self._bench, "probes": [*self._bench.get("probes", []), *self._probes()]}
        pads = [*(self._bench.get("pads") or []), *drivers]
        if pads:
            bench["pads"] = pads
        profile = self._boundary.current(inputs)
        if profile is None and not drivers:
            # A corner at the end of the run makes the solver stop there. Otherwise a pad of the chip has one.
            profile = {"kind": "pwl", "value": 0.0, "knee_v": 1.0, "points": [[0.0, 0.0], [self.horizon_s, 0.0]]}
        if profile:
            bench["loads"] = [*self._bench.get("loads", []),
                              {"id": "chip-current", **supply, **self._returns, "current": profile}]
        if self._variant.refined:
            # Wait for a complete bench. Later pad histories cannot change the corner's tolerance.
            if self._refined_reltol is None:
                self._refined_reltol = self._finer_reltol(bench)
            bench["solver"] = {**bench["solver"], "reltol": self._refined_reltol}
        return bench

    def follow(self, other: "BenchCircuit") -> None:
        """Look for abrupt events where the other circuit found them first."""
        self._locator.start_from(other._locator)

    def solve(self, run: GuestRun, inputs: tuple[InputEvent, ...]) -> Observation:
        drivers = self._drivers(run)
        # The chip's pad with the fewest states has the most room for stops.
        host = min(drivers, key=lambda pad: len(pad["states"]), default=None)

        def solved(stops: Sequence[float]) -> Observation:
            if stops and (host is None or len(host["states"]) + len(stops) > MOST_PAD_STATES):
                raise SolverFailure("STOPS: no pad of the chip has room for solver stops")
            stopping = [_with_stops(pad, [self.horizon_s, *stops]) if pad is host else pad for pad in drivers]
            return self._observe(self._driven_bench(stopping, inputs))

        scheduled = [*_scheduled(self._driven_bench(drivers, inputs), self._largest_step_s), self.horizon_s]
        found = self._locator.observe(solved, scheduled, self._rounds.changed_s(run, inputs), self._boundary.later_s(run))
        return replace(found, pads=run.pads)

    def _design_with_bench(self, bench: dict) -> dict:
        benches = [bench if item["id"] == bench["id"] else item for item in self._spec["testbenches"]]
        return {**self._design, "simulation_spec": {**self._spec, "testbenches": benches}}

    def _observe(self, bench: dict) -> Observation:
        try:
            solution = service.solve(self._design_with_bench(bench), {"bench": bench["id"], "corner": self._corner}, _LONGEST_SOLVE_S)
        except ValidationError:
            raise
        except ValueError as error:
            raise SolverFailure(str(error)) from error
        traces = {trace["name"]: trace["values"] for trace in solution.wave["traces"]}
        solver = solution.bench.get("solver", {})
        waves = Waveforms(solution.wave["x"], traces[_SUPPLY], traces.get(_ENABLE), {
            pin["gpio"]: traces[f"chip-{gpio_channel(pin['gpio'])}"]
            for pin in self._coupling["pins"] if "input" in pin},
            error_v(self._voltage_reltol, solver.get("vntol_v", _USUAL_VNTOL), traces[_SUPPLY]))
        view = self._boundary.observe(waves)
        ended = self._ended(solution)
        return Observation(view.events, view, ended, waves.times, end_s=ended.wave["x"][-1])

    def _ended(self, solution: service.Solution) -> service.Solution:
        """The solution of the bench as it is declared, without what the loop needs after its end."""
        wave = solution.wave
        times, columns = until(self.horizon_s, wave["x"], [trace["values"] for trace in wave["traces"]])
        traces = [{**trace, "values": values} for trace, values in zip(wave["traces"], columns, strict=True)]
        shown = {**wave, "x": times, "traces": traces}
        return replace(solution, bench={**solution.bench, "duration_s": self.horizon_s}, wave=shown)
