"""A field calculation without solvers, run by the lane as its child process. FIELD_CALCULATION picks how it ends."""

import os
import signal
import tempfile
import time
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from tracecad import field_jobs, worker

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
        path.write_bytes(f"TRCF {result} {revision}".encode())


def calculate(design, board, record, placed, options, progress):
    end = os.environ.get("FIELD_CALCULATION", "ready")
    progress("mesh", 0.5)
    if gate := os.environ.get("FIELD_GATE"):
        while not Path(gate).exists():
            time.sleep(0.02)
    match end:
        case "hang":
            time.sleep(600)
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
    return Found(options=options, placement={item.id: list(item.pads[0]) for item in placed}, board=board.read_text()[:20])


def place(design, settings, overrides):
    supply = SimpleNamespace(id="source:supply", pads=(("J1", "1"),), candidates=(("J1", "1"), ("J1", "2")))
    return (SimpleNamespace(**{**vars(supply), "pads": (overrides.get(supply.id, ("J1", "1")),)}),)


def record(design, settings):
    if gate := os.environ.get("FIELD_RECORD_GATE"):
        while not Path(gate).exists():
            time.sleep(0.02)
    found = small_record()
    return replace(found, waveform_sha256="b" * 64) if os.environ.get("FIELD_CALCULATION") == "changed" else found


def fill_zones(source, target):
    if os.environ.get("FIELD_CALCULATION") == "unfilled":
        raise ValueError("KiCad could not fill the copper areas of the board.")
    worker.TIMEOUT_SECONDS = float(os.environ.get("KICAD_SECONDS", worker.TIMEOUT_SECONDS))
    if os.environ.get("KICAD_CLI"):
        worker.fill_zones(source, target)
    else:
        target.write_text("(filled by kicad)")


if __name__ == "__main__":
    field_jobs.MAX_TRACE_BYTES = int(os.environ.get("FIELD_TRACE_BYTES", field_jobs.MAX_TRACE_BYTES))
    field_jobs.main(lambda: field_jobs.Engine(
        record, entries, lambda *_: [{"check": "drop", "trace": "v:J2.1", "at": 0.1, "limit": 4.9, "bound": "minimum"}],
        place, dict, calculate, fill_zones))
