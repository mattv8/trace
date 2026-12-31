"""A field calculation without solvers, run by the lane as its child process. FIELD_CALCULATION picks how it ends."""

import json
import os
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from tracecad import field_jobs, field_traces, lab_runs, worker
from tracecad.sim.allowance import Ended, Reached
from tracecad.sim.backends.thinning import TooManySamples

STACK = {"layers": {"F.Cu": [0.0, 0.035], "B.Cu": [1.565, 0.035]}, "resistivity_ohm_m": 1.72e-8, "temperature_c": 20.0,
         "via_plating_mm": 0.025, "relative_uncertainty": 0.1, "assumed": True}
PLACE = {"id": "drop-1", "kind": "drop", "net": "V5", "other_net": None, "layer": "F.Cu", "at_mm": [12.5, 8.0],
         "value": 0.0753, "unit": "V", "at": 0.0002, "text": "V5 from J1.1 to J2.1: 75.3 mV at 200 µs."}


@dataclass(frozen=True)
class Record:
    waveform_sha256: str = "a" * 64
    analysis: str = "tran"
    x: np.ndarray = None
    nets: dict = None
    pads: dict = None
    pad_volts: dict = None

    def trace(self, entry):
        pin = entry["ref"], entry["pad"]
        return -self.pads[pin] if entry["unit"] == "A" else self.pad_volts.get(pin, self.nets.get(entry["net"]))

    def moved(self, placed):
        """The supply feeds 1 A into J1 at its pad."""
        supply = {("J1", pad): np.full(len(self.x), float(("J1", pad) in placed[0].pads)) for pad in ("1", "2")}
        return replace(self, pads={**self.pads, **supply})


def small_record() -> Record:
    x = np.array([0.0, 0.1, 0.3])
    return Record(x=x, nets={"V5": x + 5}, pads={("J2", "1"): x - 1}, pad_volts={("J1", "1"): x + 6})


def entries(design, settings, record):
    pad = {"unit": "V", "net": "V5", "pad": "1", "report_name": None, "default": None}
    return [{**pad, "id": "v:J1.1", "label": "V5 at J1.1", "ref": "J1", "default": 1},
            {**pad, "id": "v:J2.1", "label": "V5 at J2.1", "ref": "J2"},
            {**pad, "id": "i:J2.1", "label": "Current at J2.1", "ref": "J2", "unit": "A"},
            *({**pad, "id": f"i:J1.{name}", "label": f"Current at J1.{name}", "ref": "J1", "pad": name, "unit": "A"}
              for name in ("1", "2") if ("J1", name) in record.pads)]


class Found:
    def __init__(self, **values):
        self.summary = {"places": [PLACE], "nets": {"V5": {"state": "ok"}, "GND": {"state": "approximate", "reason": "ideal net"}},
                        "limits": {"notes": ["Copper currents only."]}, "stack": STACK, **values}

    def write(self, path, *, result, revision):
        moved = "" if self.summary["placement"]["source:supply"] == ["J1", "1"] else " with another connection"
        path.write_bytes(f"TRCF {result} {revision}{moved}".encode())


def stop_point(name: str) -> None:
    """End this process as SIGKILL does, at the place that FIELD_KILL names. With FIELD_KILL_ONCE only the first one."""
    if os.environ.get("FIELD_KILL") == name:
        if once := os.environ.get("FIELD_KILL_ONCE"):
            if Path(once).exists():
                return
            Path(once).touch()
        os.kill(os.getpid(), signal.SIGKILL)


def calculate(design, board, record, placed, options, progress, room):
    end = os.environ.get("FIELD_CALCULATION", "ready")
    mesh = {"limited_by": "agreement"}
    is_second_try = end.startswith("full room: ") and room.memory_bytes <= int(os.environ["FIELD_ENOUGH_BYTES"])
    progress("mesh", 0.25 if is_second_try else 0.5)
    if gate := os.environ.get("FIELD_GATE"):
        while not Path(gate).exists():
            if (mark := os.environ.get("FIELD_BUDGET_OBSERVED")) and room.seconds_left() > 1200:
                Path(mark).touch()
            time.sleep(0.02)
    if is_second_try:
        end = os.environ.get("FIELD_LESS_ROOM", "ready")
        if mark := os.environ.get("FIELD_SECOND_TRY"):
            Path(mark).touch()
    elif end.startswith("full room: "):
        time.sleep(float(os.environ.get("FIELD_SECONDS", "0")))
        end = end.removeprefix("full room: ")
    match end:
        case "hang":
            time.sleep(600)
        case "work in silence":
            deadline = time.monotonic() + float(os.environ["FIELD_SECONDS"])
            while time.monotonic() < deadline:
                pass
        case "until the limit":
            while room.seconds_left() > 0:
                time.sleep(0.02)
            mesh = {"limited_by": "time"}
        case "short of time":
            mesh = {"limited_by": "time"}
        case "memory":
            kept = np.ones(80_000_000)
            time.sleep(600)
            return kept
        case "MemoryError":
            raise MemoryError
        case "crash":
            raise KeyError("internal")
        case "killed" | "litter":
            if end == "litter":
                tempfile.mkdtemp(prefix="trace-fill-")
            os.kill(os.getpid(), signal.SIGKILL)
        case "refuse":
            raise ValueError("Net V5 has a curved plane that is not supported.")
    print("a library that prints")
    return Found(options=options, room=[room.threads, room.memory_bytes], left=room.seconds_left(), samples=len(record.x),
                 limits={"notes": ["Copper currents only."], "mesh": mesh}, placement={item.id: list(item.pads[0]) for item in placed}, board=board.read_text()[:20])


def place(design, settings, overrides):
    supply = SimpleNamespace(id="source:supply", pads=(("J1", "1"),), candidates=(("J1", "1"), ("J1", "2")))
    return (SimpleNamespace(**{**vars(supply), "pads": (overrides.get(supply.id, ("J1", "1")),)}),)


def left_record(folder: Path, rows: int = 3, text: str = "currents", **proof) -> Path:
    """What a Lab run leaves in its folder."""
    folder.mkdir(exist_ok=True)
    (folder / "record.raw").write_text(text)
    (folder / "record.json").write_text(json.dumps({
        "sha256": field_jobs._sha256(folder / "record.raw"), "waveform_sha256": "a" * 64, "compiled_sha256": "c" * 64, "rows": rows,
        "share": None, **proof}))
    return folder


def run(design, settings, allowance, record):
    """The Lab run that is made again; each is a line in FIELD_RUNS."""
    assert record
    if runs := os.environ.get("FIELD_RUNS"):
        with Path(runs).open("a") as handle:
            handle.write("run\n")
    end = os.environ.get("FIELD_CALCULATION")
    place = Reached("s", 0.0042, 0.01, 0.42)
    allowance.tick(place, True)
    if end == "slow record":
        subprocess.run(["sleep", "600"], check=True, start_new_session=True)  # The solver has a process group of its own.
    if end == "record out of memory":
        raise Ended("MEMORY", place)
    gate = os.environ.get("FIELD_RECORD_GATE")
    while (gate and not Path(gate).exists()) or end == "record until the limit":
        allowance.tick(place, True)
        time.sleep(0.02)
    waveform = ("b" if end == "changed" else "a") * 64
    left_record(allowance.directory)
    if end == "no room":
        (allowance.directory / "record.raw").unlink()
        (allowance.directory / "record.json").write_text(json.dumps({"missing": "There was no room for the currents."}))
    return {"status": "simulated", "waveform_sha256": waveform, "compiled_sha256": "c" * 64}


def read(design, settings, plot, proof):
    if plot.read_text() == "cut":
        raise ValueError("The record of all currents is incomplete.")
    return small_record()


def thin(plot, target, most_rows, before):
    if os.environ.get("FIELD_CALCULATION") == "too many samples":
        raise TooManySamples
    if os.environ.get("FIELD_CALCULATION") == "no number":
        raise ValueError("The record of all currents has a value that is no number.")
    time.sleep(float(os.environ.get("FIELD_THIN_SECONDS", "0")))
    stop_point("thinning")
    target.write_text("fewer currents")
    return before.share + 0.0005, min(most_rows, 400_000)


def fill_zones(source, target, seconds_left):
    if os.environ.get("FIELD_CALCULATION") == "unfilled":
        raise ValueError("KiCad could not fill the copper areas of the board.")
    worker.TIMEOUT_SECONDS = float(os.environ.get("KICAD_SECONDS", os.environ.get("KICAD_LEAST_SECONDS", worker.TIMEOUT_SECONDS)))
    if os.environ.get("KICAD_CLI"):
        worker.fill_zones(source, target, seconds_left if "KICAD_SECONDS" not in os.environ else lambda: 0.0)
    else:
        target.write_text("(filled by kicad)")


if __name__ == "__main__":
    field_traces.MAX_BYTES = int(os.environ.get("FIELD_TRACE_BYTES", field_traces.MAX_BYTES))
    if limit := os.environ.get("FIELD_LIMIT"):
        lab_runs.limit = lambda *_: float(Path(limit).read_text())
    place_file = os.replace

    def replaced(source, target):
        place_file(source, target)
        if Path(target).parent.name == "records":
            stop_point(f"after {Path(target).suffix}")

    os.replace = replaced
    field_jobs.main(lambda: field_jobs.Engine(
        run, read, thin, lambda *_: 100, entries, lambda *_: [{"check": "drop", "trace": "v:J2.1", "at": 0.1, "limit": 4.9, "bound": "minimum"}],
        place, dict, calculate, fill_zones))
