"""The built-in garage circuit as one user of the general closed loop.

This adapter connects its deck, relay pads and test fixture to the general engine,
chip boundary and verification.
"""

import hashlib
import json
import math
import os
import re
from array import array
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from itertools import pairwise
from threading import Lock

from tracecad.firmware.inventory import EMULATOR_PARTS
from tracecad.sim.compiler.pads import emit_pads
from tracecad.sim.firmware.chip import ChipBoundary, Waveforms, value_at
from tracecad.sim.firmware.circuit import error_v, pad_corners, until
from tracecad.sim.firmware.corner import Setup, limits
from tracecad.sim.firmware.couple import couple_corners
from tracecad.sim.firmware.coupling_contracts import MAX_HORIZON_S, Coupling
from tracecad.sim.firmware.esp32 import check_mapping
from tracecad.sim.firmware.esp32_lab import DETECTOR_MV
from tracecad.sim.firmware.history import (
    NS,
    GuestRun,
    InputEvent,
    Observation,
    Rounds,
    gpio_channel,
    loop_ends_s,
)
from tracecad.sim.firmware.locate import Locator, SolverFailure
from tracecad.sim.firmware.loop import Closure, SampleSupport, close
from tracecad.sim.firmware.validity import problems
from tracecad.sim.firmware.variants import NOMINAL, Variant

from . import model
from .model import CORNERS, GARAGE, GarageSettings
from .parts import PARTS
from .rmt import PINS

COMMAND_GPIO, CONTACT_GPIO = 27, 32  # Only the diagnostic fixture reads these. On the board they are relay outputs.
SOURCES = ("accessory", "usb", "button")
_REF, _SUPPLY_PAD, _ENABLE_PAD = "U1", "3", "8"
_BENCH = "garage-built-in"
_EDGE_S = 1e-9
_CLEARANCE_S = 1e-7  # More than the last of the nine digits with which the deck writes the times of its sources.
# Datasheet v5.3 section 2.5.3: hold the chip off below 2.3 V. Taken as its power-on level; its real reset level is not stated.
_POWER_ON_V = 2.3
_PULL_OHM = 45e3  # Datasheet v5.3, table 5-3: typical internal pull-up and pull-down.
_RAIL = "3V3"
# Half the deck's own largest step. The error of the supervisor's 0.2 s timer falls with its square.
_STEP_S = 2.5e-4
_FINEST_STEP_S, _COARSEST_STEP_S = 1e-5, 5e-4
_TOLERANCE_S = 1e-5
# The deck ends a solve after 12 s, and a finer one takes 0.1 ms per step. So a longer run gets longer steps: up to this
# horizon, this largest step, and this much shorter ones for the finer solver.
_FINENESS = ((4.5, _STEP_S, 4.0), (8.0, _STEP_S, 2.0), (MAX_HORIZON_S, 4e-4, 2.0))
_BELOW_RANGE = {"longest_s": 1e-3, "reason": "The supervisor resets the chip soon after its supply leaves the operating range"}
_IGNORED = [{"gpio": 0, "reason": "BOOT has its own pull-up, and nothing in the deck drives it"},
            *({"gpio": gpio, "reason": "The UART only reaches the USB bridge, which the deck does not have"} for gpio in (1, 3))]
_MOST_SAMPLES = 10_000
SCHEMA = "trace.garage-coupling/2"
_TRANSIENT = re.compile(r"(?m)^(tran \S+ \S+ 0 )(\S+)( uic)$")
_RELTOL = re.compile(r"(options reltol=)(\S+)()")
_VNTOL = 1e-6  # Of the deck.
_LONGEST_SOLVE_S = 120.0
_CACHE_BYTES = 16 * 1024 * 1024

Steps = list[tuple[float, int]]
Length = tuple[float, tuple[int, int] | None, tuple[int, int] | None]  # In seconds, and the pad changes between which it lies.


class _Decks:
    """One corner's exact primary-method decks and their binary64 columns, up to the byte budget."""

    def __init__(self) -> None:
        self._known: OrderedDict[tuple[tuple, str], tuple[int, dict[str, array]]] = OrderedDict()
        self._bytes = 0
        self._lock = Lock()

    def find(self, identity: tuple | None, deck: str) -> dict[str, list[float]] | None:
        if identity is None:
            return None
        key = (identity, deck)
        with self._lock:
            entry = self._known.get(key)
            if entry is None:
                return None
            self._known.move_to_end(key)
            _, columns = entry
        return {name: values.tolist() for name, values in columns.items()}

    def remember(self, identity: tuple | None, deck: str, data: dict[str, list[float]]) -> None:
        if identity is None or getattr(data, "method", None) != model._INTEGRATION[0]:
            return
        size = len(deck.encode("utf-8")) + 8 * sum(map(len, data.values()))
        if size > _CACHE_BYTES:
            return
        columns = {name: array("d", values) for name, values in data.items()}
        key = (identity, deck)
        with self._lock:
            if key in self._known:
                return
            while self._known and self._bytes + size > _CACHE_BYTES:
                _, (evicted, _) = self._known.popitem(last=False)
                self._bytes -= evicted
            self._known[key] = (size, columns)
            self._bytes += size


def declaration(firmware, parameters: dict, **options) -> dict:
    """The garage's chip in the general contract, with the levels the garage deck uses at one corner."""
    mcu = PARTS["ESP32-MINI-1"]
    pads = next((part["pads"] for part in EMULATOR_PARTS.values() if part["target"] == firmware.target), {})
    low, high = {"volts": mcu["enable_low"].max}, {"supply_fraction": mcu["enable_high_ratio"].min}
    middle = {name: {"supply_fraction": 0.5} for name in ("low", "high", "rising", "falling")}
    pins = [{"gpio": gpio, "pad": pads.get(str(gpio), "unknown"),
             "output": dict.fromkeys(("high_ohm", "low_ohm"), parameters["gpio_r"]), "pull_ohm": _PULL_OHM,
             "unknown": {"longest_s": 2e-4, "reason": "ESP-IDF enables an output before it selects the pad's GPIO function"}}
            for gpio in sorted(firmware.outputs)]
    # The fixture drives its inputs with clean logic levels, so where between them the pin switches does not matter.
    pins += [{"gpio": gpio, "pad": pads.get(str(gpio), "unknown"), "input": middle} for gpio in sorted(firmware.inputs)]
    raw = {
        "id": "garage", "bench": _BENCH, "ref": _REF, "target": firmware.target, "tolerance_s": _TOLERANCE_S,
        "shortest_pulse_s": 2 * _STEP_S, "ignored": _IGNORED,
        "supply": {"pad": _SUPPLY_PAD, "on_v": _POWER_ON_V, "off_v": _POWER_ON_V, "settle_s": mcu["supply_stable_before_enable"].min,
                   "below_range": _BELOW_RANGE,
                   "operating_v": [mcu["supply_voltage"].min, mcu["supply_voltage"].max],
                   "detector_v": [mv / 1000 for mv in DETECTOR_MV]},
        "enable": {"pad": _ENABLE_PAD, "minimum_low_s": mcu["enable_low_time"].min,
                   "thresholds": {"low": low, "falling": low, "rising": high, "high": high}},
        "pins": pins, **options}
    return Coupling.model_validate(raw).model_dump(exclude_none=True)


@dataclass(frozen=True)
class Fixture:
    """What surrounds the firmware during a run.

    Sources are lists of (time_s, volts) that replace the scenario's own. Inputs are lists of (time_s, level) that a
    test jig applies to a GPIO. A GPIO named in `feedback` reads whether that relay's contact conducts. step_s is the
    solver's largest step.
    """

    settings: dict
    horizon_s: float
    step_s: float = _STEP_S
    sources: dict[str, list[tuple[float, float]]] = field(default_factory=dict)
    inputs: dict[int, Steps] = field(default_factory=dict)
    feedback: dict[int, str] = field(default_factory=dict)

    def __post_init__(self):
        if self.settings["scenario"] in ("sweep", "crash") or self.settings["fault"] != "none":
            raise ValueError("Unsupported garage coupling scenario or fault")
        if type(self.horizon_s) not in (float, int) or not 0 < self.horizon_s <= MAX_HORIZON_S:
            raise ValueError(f"A coupled garage run lasts at most {MAX_HORIZON_S:g} s")
        if not _FINEST_STEP_S <= self.step_s <= _COARSEST_STEP_S:
            raise ValueError(f"The solver's largest step is {_FINEST_STEP_S:g} to {_COARSEST_STEP_S:g} s")
        for name, points in self.sources.items():
            times = [moment for moment, _ in points]
            if name not in SOURCES or not _timed(times) or times[-1] < self.horizon_s:
                raise ValueError(f"Source {name} needs increasing times from zero to the end of the run")
        for gpio, steps in self.inputs.items():
            if not _timed([moment for moment, _ in steps]) or any(level not in (0, 1) for _, level in steps):
                raise ValueError(f"Input GPIO{gpio} needs levels at increasing times from zero")
        if not set(self.feedback.values()) <= set(PINS) or set(self.feedback) & set(self.inputs):
            raise ValueError("Contact feedback needs a relay and a GPIO of its own")

    @property
    def gpios(self) -> set[int]:
        return {*self.inputs, *self.feedback}


def _timed(times: Sequence[float]) -> bool:
    return bool(times) and times[0] == 0 and all(earlier < later for earlier, later in pairwise(times))


@dataclass(frozen=True)
class GarageSolution:
    """One solved garage deck, with the digests and checks a coupled report needs."""

    run: model._Run
    highs: dict[str, list[tuple[float, float]]]
    compiled_sha256: str
    sample_support: SampleSupport = field(default_factory=SampleSupport)

    @property
    def waveform_sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.run.data).encode()).hexdigest()

    def checks(self) -> list[dict]:
        return [self._contact_check(name) for name in PINS]

    def _contact_check(self, name: str) -> dict:
        """Every contact closure follows one driven pulse within the relay's switching times, on every solver sample.

        The check states every length that it compares, with the changes of the pad between which this lies. A contact belongs
        to the change that it follows, so both move together.
        """
        relay, end_s = PARTS["AQY212S"], self.run.time[-1]
        closing, release = relay["turn_on_time"].max + 5e-4, relay["turn_off_time"].max + 5e-4
        closures, highs = self.run.contact(name), self.highs[name]

        def change(moment: float) -> tuple[int, int] | None:
            return (PINS[name], round(moment * NS)) if 0 < moment < end_s else None

        def follows(start: float, high: float) -> list[Length]:
            """How much later or earlier a closure could begin and still follow this pulse. Below zero it does not."""
            return [(start - high, change(high), change(high)), (high + closing - start, change(high), change(high))]

        def fits(start: float, stop: float, high: float, low: float) -> list[Length]:
            return follows(start, high) + ([] if stop == end_s else [(low + release - stop, change(low), change(low))])

        def room(lengths: list[Length]) -> float:
            return min(length for length, *_ in lengths)

        explained = {start: max((fits(start, stop, *pulse) for pulse in highs), key=room, default=[(-math.inf, None, None)]) for start, stop in closures}
        # A pulse can be too short to close anything, or else a contact has to close in time.
        lasting = {high: (low - high - closing, change(high), change(low)) for high, low in highs}
        answered = {high: max((follows(start, high) for start, _ in closures), key=room, default=[(-math.inf, None, None)])
                    for high, (spare, *_) in lasting.items() if spare > 0}
        problems = [f"closure at {start:.6f} s follows no pulse" for start, lengths in explained.items() if room(lengths) < 0]
        problems += [f"pulse at {high:.6f} s closed nothing" for high, lengths in answered.items() if room(lengths) < 0]
        spans = ", ".join(f"{start:.6f}–{stop:.6f} s{' (still closed at the end)' if stop == end_s else ''}"
                          for start, stop in closures) or "never closed"
        lengths = [length for found in (*explained.values(), *answered.values(), lasting.values()) for length in found]
        return {"name": f"{name} contact follows its pad", "status": "fail" if problems else "pass",
                "detail": "; ".join([*problems, f"contact {spans}"])[:900],
                "margin_s": min((abs(length) for length, *_ in lengths), default=math.inf), "lengths": lengths,
                "closures_s": [list(closure) for closure in closures]}


class GarageCircuit:
    """One corner of the garage deck, for one closed loop. Every call solves it from time zero."""

    def __init__(self, design: dict, fixture: Fixture, coupling: dict, corner: str, variant: Variant):
        self._fixture, self._variant, self._corner = fixture, variant, corner
        self._coupling = coupling
        self._parameters = model._parameters(design, fixture.settings, corner)
        self._largest_step_s = fixture.step_s / (coupling["step_ratio"] if variant.refined else 1)
        detector = {"detector_offset_v": self._parameters["brownout"] - DETECTOR_MV[0] / 1000}
        self._boundary = ChipBoundary(coupling, fixture.horizon_s, variant, detector)
        self._stimulus = self._sources()
        self._end_s = loop_ends_s(coupling["tolerance_s"], fixture.horizon_s)
        tolerance_s = coupling["tolerance_s"] / (coupling["step_ratio"] if variant.refined else 1)
        self._locator = Locator(self._largest_step_s, tolerance_s, _CLEARANCE_S, _written)
        self._rounds = Rounds()
        self._decks: _Decks | None = None
        self._can_read_decks = False

    @property
    def max_step_s(self) -> float:
        return self._largest_step_s

    def _pads(self, run: GuestRun) -> tuple[dict[str, list[tuple[float, int | str]]], list[dict]]:
        """States of all three relay pads, where one the guest does not drive stays released, and their internal pulls.

        The deck has drivers of its own but no pulls.
        """
        nets = {str(gpio): {"net": f"gpio_{name}", "supply_net": _RAIL} for name, gpio in PINS.items()}
        drivers = {pad["id"]: pad for pad in self._boundary.drivers(run, nets)}
        released = {"states": [{"time_s": 0.0, "level": "Z"}]}
        pads = {}
        for gpio in PINS.values():
            states = drivers.get(f"chip-{gpio_channel(gpio)}", released)["states"]
            pads[str(gpio)] = [(state["time_s"], state["level"] if state["level"] == "Z" else int(state["level"])) for state in states]
        return pads, self._boundary.pulls(run, nets)

    def _sources(self) -> dict[str, list[tuple[float, float]]]:
        stop = self._fixture.horizon_s
        return model._stimulus(self._fixture.settings, {}, stop) | {
            name: [*points, (stop + 1, points[-1][1])] if points[-1][0] <= stop else points
            for name, points in self._fixture.sources.items()}

    def _deck(self, stimulus: dict, pads: dict) -> str:
        """The lab's deck with this loop's largest step and, for a finer solver, its relative tolerance."""
        deck = model._deck(self._fixture.settings, self._parameters, stimulus, self._end_s, pads)
        ratio = self._coupling["reltol_ratio"] if self._variant.refined else 1
        for pattern, value in ((_TRANSIENT, lambda _: self._largest_step_s), (_RELTOL, lambda own: own / ratio)):
            deck, count = pattern.subn(lambda match, value=value: f"{match[1]}{value(float(match[2])):.9g}{match[3]}", deck)
            if count != 1:
                raise ValueError("The garage deck has no solver settings to change")
        return deck

    def follow(self, other: "GarageCircuit") -> None:
        """Look for abrupt events where the other circuit found them first."""
        self._locator.start_from(other._locator)
        if self is not other and not self._variant.refined and self._end_s == other._end_s:
            self._decks = other._decks
            self._can_read_decks = other._decks is not None
        elif self is not other:
            self._decks = None
            self._can_read_decks = False

    def _initially_off(self, first_s: float, pads: dict, pulls: list[dict]) -> bool:
        """Justify the unsampled first UIC step from the deck, not from the voltage at its end.

        Storage starts discharged. Both feeds ramp from zero; before the buck or mux can turn on there
        is no source for the module or LEDs. No button, input, pad or pull may switch in this interval.
        """
        p = self._parameters
        off_v = min(p["uvlo_fall"], p["mux_valid"], p["enable_low"], self._coupling["supply"]["on_v"])
        for name, points in self._stimulus.items():
            if points[0] != (0.0, 0.0) or len(points) < 2:
                return False
            end_s, level = map(_written, points[1])
            if end_s <= first_s:
                return False
            if name in ("accessory", "usb"):
                # UIC starts with at most one hundredth of the first ramp to a breakpoint.
                if first_s > end_s / 100 or not 0 <= level * first_s / end_s < off_v:
                    return False
            elif level != 0:
                return False
        if any(when <= first_s for steps in self._fixture.inputs.values() for when, _ in steps[1:]):
            return False
        if any(states[0][1] == 1 or any(t <= first_s for t, _ in states[1:]) for states in pads.values()):
            return False
        return all(pull["states"][0]["level"] != "1" and
                   all(state["time_s"] > first_s for state in pull["states"][1:]) for pull in pulls)

    def solve(self, run: GuestRun, inputs: tuple[InputEvent, ...]) -> Observation:
        if not self._can_read_decks and not self._variant.refined:
            self._decks = _Decks()
        pads, pulls = self._pads(run)
        lines = emit_pads(pulls, {net: net for net in (_RAIL, *(pad["net"] for pad in pulls))})
        scheduled = [_written(moment) for points in self._stimulus.values() for moment, _ in points] + [_written(self._fixture.horizon_s)]
        scheduled += [moment + offset for states in pads.values() for moment, _ in states for offset in (0.0, _EDGE_S)]
        scheduled += [corner for pad in pulls for corner in pad_corners(pad)]

        def solved(stops: Sequence[float]) -> Observation:
            button = _with_stops(self._stimulus["button"], [self._fixture.horizon_s, *stops])
            deck = self._deck(self._stimulus | {"button": button}, pads)
            return self._observe(pads, deck.replace(".control", "\n".join([*lines, ".control"]), 1))

        found = self._locator.observe(solved, scheduled, self._rounds.changed_s(run, inputs), self._boundary.later_s(run))
        first_s = found.times[0]
        support = SampleSupport(first_s if self._initially_off(first_s, pads, pulls) else 0.0, _jig_times(self._fixture.inputs))
        return replace(found, pads=run.pads, solution=replace(found.solution, sample_support=support))

    def _deck_data(self, deck: str) -> dict[str, list[float]]:
        identity = _solver_identity()
        if self._can_read_decks and self._decks is not None:
            known = self._decks.find(identity, deck)
            if known is not None:
                return known
        data = _solved(deck, self._end_s)
        if self._decks is not None and identity is not None and _solver_identity() == identity:
            self._decks.remember(identity, deck, data)
        return data

    def _observe(self, pads: dict, deck: str) -> Observation:
        data = self._deck_data(deck)
        view = self._boundary.observe(self._waveforms(data, float(_RELTOL.search(deck)[2])))
        times, columns = until(self._fixture.horizon_s, data["time"], [data[name] for name in data if name != "time"])
        ended = {"time": times, **dict(zip((name for name in data if name != "time"), columns, strict=True))}
        highs = {name: [(max(start, 0.0), stop) for start, stop in _high_spans(pads[str(gpio)], self._fixture.horizon_s)]
                 for name, gpio in PINS.items()}
        solution = GarageSolution(model._Run(self._corner, ended, self._parameters), highs,
                                  hashlib.sha256(deck.encode()).hexdigest())
        return Observation(view.events, view, solution, data["time"], end_s=times[-1])

    def _waveforms(self, data: dict, reltol: float) -> Waveforms:
        rail, pins = data["v(3V3)"], {}
        # A contact reads as the share of its fixture current that flows; half of it counts as closed.
        full = _full_current(self._parameters)
        for gpio, relay in self._fixture.feedback.items():
            pins[gpio] = [volts * min(abs(current) / full, 1.0)
                          for volts, current in zip(rail, data[f"i(Vloop_{relay})"], strict=True)]
        return _with_inputs(Waveforms(data["time"], rail, data["v(EN)"], pins, error_v(reltol, _VNTOL, rail)), self._fixture.inputs)


def _solved(deck: str, end_s: float) -> dict[str, list[float]]:
    """The deck with the first integration method that finishes, as in the lab.

    It may take far longer than there. A verdict must not depend on how busy the machine is.
    """
    usual, *others = model._INTEGRATION
    for method in (usual, *others):
        try:
            data = model.solve(deck.replace(usual, method), end_s, _LONGEST_SOLVE_S)
            if not isinstance(data, model._Solution):
                data = model._Solution(data)
            data.method = method
            return data
        except model.LabUnavailable as error:
            failure = error
    raise SolverFailure(f"the garage solver failed: {failure}")


_DEFAULT_SOLVED = _solved
_DEFAULT_LAB_SOLVE = model.solve


def _solver_identity() -> tuple | None:
    executable = model.shutil.which("ngspice")
    if executable is None:
        if _solved is not _DEFAULT_SOLVED or model.solve is not _DEFAULT_LAB_SOLVE:
            return (id(_solved), id(model.solve), None)
        return None
    try:
        info = os.stat(executable)
    except OSError:
        return None
    return (
        id(_solved),
        id(model.solve),
        executable,
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _full_current(parameters: dict) -> float:
    """What flows in the fixture through a closed contact."""
    return parameters["fixture_v"] / (parameters["fixture_r"] + parameters["contact_r"])


def _written(moment_s: float) -> float:
    """The time the deck states for a corner of a source: nine digits."""
    return float(f"{moment_s:.9g}")


def _with_stops(points: list[tuple[float, float]], stops: Sequence[float]) -> list[tuple[float, float]]:
    """Points on the straight lines of a piecewise linear source, clear of its corners and of the stops before. The solver stops at each."""
    found = [*points]
    for stop in stops:
        index = bisect_right(found, stop, key=lambda point: point[0])
        (start, before), (end, after) = found[index - 1:index + 1]
        if min(stop - start, end - stop) > _CLEARANCE_S:
            found.insert(index, (stop, before + (after - before) * (stop - start) / (end - start)))
    return found


def _high_spans(states: Sequence[tuple[float, int | str]], horizon_s: float) -> list[tuple[float, float]]:
    ends = [moment for moment, _ in states[1:]] + [horizon_s]
    return [(start, end) for (start, level), end in zip(states, ends, strict=True) if level == 1]


def _jig_times(inputs: dict[int, Steps]) -> frozenset[float]:
    return frozenset(moment + offset for steps in inputs.values() for moment, _ in steps[1:] for offset in (0.0, _EDGE_S))


def _with_inputs(waves: Waveforms, inputs: dict[int, Steps]) -> Waveforms:
    """Add the jig's inputs at supply level, with every step as two samples of its own."""
    times = list(waves.times)
    names = ["supply", "enable", *waves.pins]
    columns = [list(waves.supply), list(waves.enable), *(list(values) for values in waves.pins.values())]
    moments = _jig_times(inputs)
    for moment in sorted(moments - set(times)):
        index = bisect_left(times, moment)
        if not 0 < index < len(times):
            continue
        share = (moment - times[index - 1]) / (times[index] - times[index - 1])
        for values in columns:
            values.insert(index, values[index - 1] + share * (values[index] - values[index - 1]))
        times.insert(index, moment)
    found = dict(zip(names, columns, strict=True))
    supply, enable = found.pop("supply"), found.pop("enable")
    for gpio, steps in inputs.items():
        starts = [0.0] + [moment + _EDGE_S for moment, _ in steps[1:]]
        found[gpio] = [volts * steps[bisect_right(starts, moment) - 1][1] for moment, volts in zip(times, supply, strict=True)]
    return Waveforms(times, supply, enable, found, waves.error_v)


def _setup(design: dict, firmware, fixture: Fixture, corner: str, **options) -> Setup:
    from tracecad import lab

    if lab.circuit_model(design) is not GARAGE:
        raise ValueError("Garage circuit or pad mapping does not match the model")
    relays = set(PINS.values())
    if set(firmware.inputs) != fixture.gpios or set(firmware.outputs) != relays - fixture.gpios:
        raise ValueError("Firmware GPIO directions do not match fixture mapping")
    coupling = declaration(firmware, model._parameters(design, fixture.settings, corner), **options)
    check_mapping(design, coupling)
    return Setup(coupling, firmware.guest(coupling, fixture.horizon_s),
                 lambda variant: GarageCircuit(design, fixture, coupling, corner, variant))


def couple_garage(design: dict, settings: dict, firmware, *, horizon_s: float, corners: Sequence[str] = CORNERS,
                  sources: dict | None = None, inputs: dict[int, Steps] | None = None,
                  feedback: dict[int, str] | None = None, step_s: float | None = None, **options) -> dict:
    """Close and verify the loop of trusted firmware and the garage circuit, on its own at every corner.

    The solver's steps and the shortest pulse that they show follow from the length of the run unless they are given.
    """
    if not corners or not set(corners) <= set(CORNERS):
        raise ValueError("UNKNOWN_CORNER: the garage has a nominal, a low and a high corner")
    usual_step_s, ratio = next((step, ratio) for up_to_s, step, ratio in _FINENESS if horizon_s <= up_to_s or up_to_s == MAX_HORIZON_S)
    step_s, ratio = step_s or usual_step_s, options.get("step_ratio", ratio)
    options = {"step_ratio": ratio, "shortest_pulse_s": 2 * step_s / ratio, **options}
    fixture = Fixture(GarageSettings.model_validate(settings).model_dump(), horizon_s, step_s, sources or {}, inputs or {},
                      feedback or {})
    return couple_corners({corner: _setup(design, firmware, fixture, corner, **options) for corner in corners}, horizon_s)


def run_coupled(design: dict, settings: dict, firmware, *, duration_s: float, step_s: float,
                command_s: float | None = None) -> dict:
    """One nominal closed loop without any verification, reported on a grid of step_s that does not affect the feedback.

    The fields mean what they did when the coupling was sampled. An adapter that can only step is refused: the loop
    replays the firmware from power-on.
    """
    if not hasattr(firmware, "guest"):
        raise ValueError("ADAPTER: this coupling replays the firmware and needs guest(). Couple an adapter that steps "
                         "with tracecad.sim.firmware.protocol.couple")
    if type(step_s) not in (float, int) or not math.isfinite(step_s) or not 1e-6 <= step_s <= duration_s:
        raise ValueError("Invalid coupling report step")
    if duration_s / step_s > _MOST_SAMPLES:
        raise ValueError(f"Coupling report budget exceeded: at most {_MOST_SAMPLES} steps")
    if command_s is not None and (type(command_s) not in (float, int) or not 0 <= command_s <= duration_s):
        raise ValueError("Invalid fixture command time")
    command = {} if command_s is None else {COMMAND_GPIO: [(0.0, 0), (command_s, 1)] if command_s else [(0.0, 1)]}
    fixture = Fixture(GarageSettings.model_validate(settings).model_dump(), duration_s, inputs=command,
                      feedback={CONTACT_GPIO: "door"} if command else {})
    setup = _setup(design, firmware, fixture, "nominal")
    closure = close(setup.guest, setup.circuit_for(NOMINAL), limits(setup.coupling, fixture.horizon_s))
    own = setup.guest.doubts(closure.inputs, closure.observation)
    doubts, assumed = problems(setup.coupling, closure.run, closure.observation, own)
    limitations = [f"From {doubt.start_s:.6f} s: {doubt.text}." for doubt in doubts]
    if closure.unfinished:
        limitations.insert(0, f"Unfinished: {closure.unfinished}.")
    if any(change.unknown for change in closure.run.pads):
        limitations.append("A pad with an unknown state is taken as released; couple_garage bounds its effect.")
    return {
        "schema": SCHEMA, "status": "inconclusive" if limitations else "simulated", "qualifying": False,
        "target": firmware.target, "image_sha256": firmware.image_sha256, "events": _drive_events(closure),
        "samples": _samples(closure, fixture, step_s, duration_s),
        "boot_resets_ns": [reset.at_ns for reset in closure.run.resets if reset.origin == "second core start"],
        "limitations": [
            "Nominal-corner behavioral simulation is nonqualifying, not a physical measurement.",
            "GPIO27 command and GPIO32 door-contact feedback, when enabled, are fixture-only and not board wiring.",
            "Contact feedback uses an assumed midpoint fixture-current threshold.",
            "One loop with the declared switching points. couple_garage repeats it and tries the other valid ones.",
            *(f"From {item.spell.start_s:.6f} to {item.spell.end_s:.6f} s the chip is assumed to keep working below its range."
              for item in assumed),
            *limitations],
    }


def _drive_events(closure: Closure) -> list[dict]:
    levels = {"0": 0, "1": 1}
    return [{"pin": str(change.gpio), "time_s": change.at_ns / NS, "level": levels.get(change.drive, change.drive)}
            for change in closure.shown.pads if any(change.gpio == gpio for gpio in PINS.values())]


def _samples(closure: Closure, fixture: Fixture, step_s: float, duration_s: float) -> list[dict]:
    """The state of every pin at each point of the report grid, with the supply and the enable as they are there.

    An output is what the firmware drives. The command and the contact are what the fixture applies, also while the chip
    is off. `power` is a supply above the brown-out level, and `reset` a chip without it or with its enable below the
    high level.
    """
    tracks: dict[str, list[tuple[float, int | str]]] = {str(gpio): steps for gpio, steps in fixture.inputs.items()}
    for event in _drive_events(closure):
        if int(event["pin"]) not in fixture.gpios:
            tracks.setdefault(event["pin"], []).append((event["time_s"], event["level"]))

    def at(name: str, moment: float) -> int | str:
        track = tracks[name]
        return track[bisect_right(track, moment, key=lambda item: item[0]) - 1][1]

    data, parameters = closure.solution.run.data, closure.solution.run.p
    samples = []
    for index in range(math.ceil(duration_s / step_s - 1e-9) + 1):
        moment = min(index * step_s, duration_s)
        rail, enable = (value_at(data["time"], data[name], moment) for name in ("v(3V3)", "v(EN)"))
        power = rail >= parameters["brownout"]
        pins = {name: at(name, moment) for name in tracks}
        for gpio, relay in fixture.feedback.items():
            pins[str(gpio)] = int(abs(value_at(data["time"], data[f"i(Vloop_{relay})"], moment)) >= _full_current(parameters) / 2)
        samples.append({"time_s": moment, "pins": dict(sorted(pins.items())),
                        "power": power, "reset": not power or enable < parameters["enable_high"] * rail})
    return samples
