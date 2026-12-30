"""Runs with an allowance: they end when they are done, or when their allowance, the memory or the disk ends them.

The solver writes into a pipe, and `backends/pipe.py` sorts its rows into a file. Columns are read from it afterwards, beside the ticks of the
run, and for many samples in a process of their own.
"""

import json
import math
import os
import re
import signal
import sys
import tempfile
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from ..own_code import module_command
from . import children, device_loading, evaluation
from .allowance import TICK_S, Broken, Course, Ended, Reached
from .backends import digital, isolated, ngspice, pipe
from .backends.plot import Plot
from .evaluation import Verdict

# Up to 100,000 samples with 10 probes are evaluated in this process.
APART_NUMBERS = 1_100_000
_NOT_YET = 0.999  # The largest share of a run whose solver has not ended.
_START = re.compile(r"(?m)^(\.tran \S+ \S+ )(\S+)")
_PIPE = [sys.executable, "-I", "-S", str(Path(pipe.__file__))]
_RECORD_SHARE = 4  # A record may take one part in so many of the free disk.
_RECORD, _PROOF = "record.raw", "record.json"
_NO_ROOM = "The disk had no room for the currents of this run, so they were not kept."
_evaluating = threading.Lock()


@dataclass(frozen=True)
class Solved:
    """A run whose solver has ended well. Its files last as long as the context of `solved`."""

    order: dict  # For `evaluation.judge_plot`.
    compiled_sha256: str
    course: Course

    def judged(self) -> Verdict:
        verdict = self._judged()
        self._prove_record(verdict.waveform_sha256, verdict.record_sha256)
        return verdict

    def wave(self) -> dict:
        """Every sample, in the memory of this process."""
        def read(dropped: threading.Event) -> tuple[dict, str | None, str | None]:
            wave = evaluation.plot_wave(self.order, dropped.is_set)
            record = self.order["record"]
            return (wave, evaluation.waveform_digest(wave), evaluation.file_digest(record)) if record else (wave, None, None)

        wave, *digests = children.meanwhile(self.course, read)
        self._prove_record(*digests)
        return wave

    def _judged(self) -> Verdict:
        plot = self.order["plot"]
        if plot["rows"] * len(plot["names"]) <= APART_NUMBERS:
            return children.meanwhile(self.course, lambda dropped: evaluation.judge_plot(self.order, dropped.is_set))
        while not _evaluating.acquire(timeout=TICK_S):
            self.course.tick()
        try:
            return _apart(self.order, self.course, self.course.allowance.memory_bytes, can_pause=False)
        finally:
            _evaluating.release()

    def _prove_record(self, waveform_sha256: str | None, record_sha256: str | None) -> None:
        """Say which run the record belongs to. It counts only with this file beside it, which is why it comes last."""
        if not record_sha256:
            return
        folder = self.course.allowance.directory
        proof = {"sha256": record_sha256, "waveform_sha256": waveform_sha256, "compiled_sha256": self.compiled_sha256,
                 "rows": self.order["plot"]["rows"], "share": None}
        written = folder / f"{_PROOF}.new"
        try:
            written.write_text(json.dumps(proof), encoding="ascii")
            written.replace(folder / _PROOF)
        except OSError as error:
            if error.errno not in pipe.NO_ROOM:
                raise
            # The file that says why there are no currents is there since the start.
            written.unlink(missing_ok=True)
            (folder / _RECORD).unlink()


@contextmanager
def _full_disk_ends(course: Course) -> Iterator[None]:
    try:
        yield
    except OSError as error:
        if error.errno not in pipe.NO_ROOM:
            raise
        raise course.ended("DISK") from error


@contextmanager
def solved(compiled: dict, compiled_sha256: str, bench: dict, course: Course, recorded: list[str] | None = None,
           stress_targets=(), *, loading_plan: tuple[dict, ...] | list[dict] = (),
           corner: dict | None = None) -> Iterator[Solved]:
    """Run the solver on one circuit, and leave a record of these further vectors in the folder of the allowance.

    ValueError is a fault of the circuit, Ended the end of what is allowed.
    """
    folder = course.allowance.directory
    with _full_disk_ends(course), tempfile.TemporaryDirectory(prefix="solver-", dir=folder) as own:
        try:
            try:
                order = _Solver(compiled, bench, course, Path(own)).run(
                    recorded, device_loading.sensed_vectors(loading_plan), stress_targets=stress_targets)
            except (KeyError, TypeError, OverflowError):
                raise ValueError("Invalid simulation request or output") from None
            order["loading_plan"], order["corner"] = loading_plan, corner
            yield Solved(order, compiled_sha256, course)
        except BaseException:
            for name in (_RECORD, _PROOF):
                (folder / name).unlink(missing_ok=True)
            raise


def judged_digital(design: dict, bench: dict, corner: dict, compiled: dict, course: Course, stress_targets=()) -> Verdict:
    """A digital bench. One that turns out long moves to a process of its own, which starts from the beginning."""
    course.wait_for_turn()

    def short(_: threading.Event) -> Verdict:
        return evaluation.judge(bench, compiled, evaluation.digital_wave(design, bench, corner), stress_targets)

    try:
        verdict = children.meanwhile(course, short)
    except digital.TooLong:
        end = float(bench["duration_s"])
        course.reach(Reached("s", 0.0, end, 0.0))
        course.wait_for_turn()
        needed = {"components": design["components"], "simulation_spec": {"bindings": design["simulation_spec"]["bindings"]}}
        order = {"design": needed, "bench": bench, "corner": corner, "compiled": {"models": evaluation.judged_models(compiled)}}
        if stress_targets:
            order["stress_targets"] = list(stress_targets)
        verdict = _apart(order, course, course.allowance.memory_bytes // 4, can_pause=True,
                         take=lambda answer: course.reach(_place("s", answer["x"], end)))
    course.reach(_done("s", float(bench["duration_s"])))
    course.tick()
    return verdict


def digital_wave(design: dict, bench: dict, corner: dict, course: Course) -> dict:
    """Every sample of a digital bench of any length, in the memory of this process."""
    course.wait_for_turn()
    end = float(bench["duration_s"])

    def reach(time_s: float) -> None:
        course.reach(_place("s", time_s, end))
        course.wait_for_turn()

    try:
        wave = children.meanwhile(course, lambda _: evaluation.digital_wave(design, bench, corner))
    except digital.TooLong:
        wave = evaluation.digital_wave(design, bench, corner, reach)
    course.reach(_done("s", end))
    course.tick()
    return wave


def _apart(order: dict, course: Course, memory_bytes: int, *, can_pause: bool, take: Callable[[dict], None] = dict) -> Verdict:
    """The verdict from a process of its own, which may use so much memory."""
    with children.Child(module_command("tracecad.sim.apart"), {**order, "memory_bytes": memory_bytes}) as child:
        answer = child.follow(course, take, can_pause)
    if answer["end"] == "refused":
        raise ValueError(answer["reason"])
    if answer["end"] != "verdict":
        raise course.ended("MEMORY")
    return Verdict(**answer["verdict"])


def _place(axis: str, value: float, end: float) -> Reached:
    return Reached(axis, min(value, end), end, min(value / end, _NOT_YET))


def _done(axis: str, end: float) -> Reached:
    return Reached(axis, end, end, 1.0)


class _Solver:
    """The runs of ngspice that one bench needs: mostly one, and for the ranges of a sweep of frequencies one before it."""

    def __init__(self, compiled: dict, bench: dict, course: Course, folder: Path) -> None:
        self._is_isolated = ngspice.check_request(compiled, bench)
        self._compiled, self._bench, self._course, self._folder = compiled, bench, course, folder
        self._analysis, self._axis = bench["analysis"], ngspice.axis_unit(bench)

    def run(self, recorded: list[str] | None, sensed: tuple[str, ...] | list[str] = (), *,
            stress_targets=()) -> dict:
        """The order for the evaluation of the finished run."""
        if self._is_isolated:
            self._course.tick()
        else:
            self._course.wait_for_turn()
        guards = self._compiled.get("guards", [])
        if self._analysis == "ac" and guards:
            watched = _once(guard["vector"] for guard in guards)
            point, _, _ = self._solve(self._compiled["operating_point"], watched, None, lambda _: None)
            ngspice._check_guards(evaluation.read_plot(point), guards)
            guards = []
        columns = _once([*self._compiled["vectors"], *(guard["vector"] for guard in guards), *sensed])
        self._rows_left = self._room(len({name.lower() for name in columns}) + (self._analysis != "op"))
        kept = self._course.allowance.directory / _RECORD
        if recorded is not None:
            # Holds until the record is proven. On a full disk nobody could write it then.
            kept.with_name(_PROOF).write_text(json.dumps({"missing": _NO_ROOM}), encoding="ascii")
        record = None if recorded is None else self._record(columns, recorded)
        plot, version, is_recorded = self._solve(self._compiled["deck"], columns, record, self._follow)
        if is_recorded:
            (self._folder / _RECORD).replace(kept)
        self._course.reach(_done(self._axis, self._end))
        return evaluation.plot_order(plot, self._compiled, self._bench, version, guards,
                                     str(kept) if is_recorded else None, stress_targets)

    @property
    def _end(self) -> float:
        if self._analysis == "tran":
            return float(self._bench["duration_s"])
        return 0.0 if self._analysis == "op" else float(self._bench["sweep"]["stop"])

    @property
    def _fewest_rows(self) -> int:
        """The solver takes at least one sample for each of its longest steps. Mostly it takes many more."""
        if self._analysis == "tran":
            solver = self._bench.get("solver") or {}
            recorded = self._bench["duration_s"] - solver.get("record_from_s", 0)
            return math.floor(recorded / solver.get("max_step_s", self._bench["step_s"]))
        return 1 if self._analysis == "op" else int(self._bench["sweep"]["points"])

    def _room(self, columns: int) -> int:
        """How many rows can be evaluated. A run that needs more in any case is refused."""
        memory_bytes = self._course.allowance.memory_bytes
        # What is evaluated in this process always fits.
        room = max(evaluation.most_rows(columns, self._analysis == "ac", memory_bytes), APART_NUMBERS // columns)
        if self._is_isolated:
            room = min(room, isolated.most_rows(columns, self._analysis == "ac", memory_bytes))
        if self._fewest_rows > room:
            raise Ended("MEMORY", self._course.reached, needed_samples=self._fewest_rows, room_samples=room)
        return room

    def _record(self, columns: list[str], recorded: list[str]) -> tuple[list[str], int] | None:
        """All vectors of the record and how large it may get, or None if it cannot fit."""
        saved = _once([*(name.lower() for name in columns), *recorded])
        most_bytes = pipe.free_bytes(str(self._folder)) // _RECORD_SHARE
        size = self._fewest_rows * len(saved) * (16 if self._analysis == "ac" else 8)
        return (saved, most_bytes) if size <= most_bytes else None

    def _follow(self, answer: dict) -> None:
        """What the solver has reached. A run whose rows no longer fit into the memory ends here."""
        if self._analysis == "tran":
            places = [place for place in (answer["x"], answer["place"]) if place is not None and math.isfinite(place)]
            if places:
                self._course.reach(_place("s", max(0.0, *places), self._end))
        elif self._analysis != "op" and answer["seen"]:
            share = min(answer["seen"] / self._bench["sweep"]["points"], _NOT_YET)
            self._course.reach(Reached(self._axis, answer["x"], self._end, share))
        if answer["kept"] > self._rows_left:
            raise self._course.ended("MEMORY")

    def _solve(self, deck: str, columns: list[str], record: tuple[list[str], int] | None,
               take: Callable[[dict], None]) -> tuple[Plot, str, bool]:
        """The plot of one deck, the version of its solver, and whether the record is whole."""
        saved, record_bytes = record or (columns, 0)
        ngspice.check_deck(deck, saved, self._is_isolated)
        save = f"\n.save {' '.join(saved)}\n"
        if self._is_isolated:
            plot, version = isolated.solve(deck + save, columns, self._folder, self._course, take)
            return plot, version, False
        with ngspice.native_solver() as solver:
            start, deck = _from_zero(deck)
            (self._folder / "circuit.cir").write_text(f"{deck}{save}.end\n", encoding="ascii")
            order = {"executable": solver.executable, "deck": "circuit.cir", "start": start, "record_bytes": record_bytes,
                     "columns": [name.lower() for name in columns], "patterns": ngspice.PATTERNS}
            environment = {"PATH": os.defpath, "HOME": str(self._folder), "LC_ALL": "C"}
            with children.Child(_PIPE, order, cwd=self._folder, env=environment) as child:
                answer = child.follow(self._course, take)
            if answer["end"] == "killed":
                raise Broken(f"The process around the solver ended with {signal.SIGKILL.name}")
            if answer["end"] == "disk":
                raise self._course.ended("DISK")
            take(answer)
            ngspice.refuse_failed(answer["exit"], answer["found"], "Simulation failed or exceeded its limits")
            solver.check_stamp(answer["header"].encode("latin-1"))
        if not answer["whole"] or not answer["kept"]:
            raise ValueError("Invalid or incomplete simulation output")
        header = answer["header"].partition("Variables:")[0]
        plot = Plot(str(self._folder / "plot"), answer["names"], "complex" in header.partition("Flags:")[2].partition("\n")[0], answer["kept"])
        return plot, solver.version, answer["recorded"]


def _once(names: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(names))


def _from_zero(deck: str) -> tuple[str, str]:
    """The text of the time from which a deck records, and the deck that records from zero.

    The solver neither writes nor prints anything before that time, so nobody would know how far it is.
    """
    found = _START.search(deck)
    return (found[2], _START.sub(r"\g<1>0", deck, count=1)) if found else ("0", deck)
